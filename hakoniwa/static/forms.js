// 按集合声明（/api/schema）生成表单。字段类型：text longtext date number int choice bool ref。
import { el, api, icon, toast, confirmDialog } from './lib.js';

let schemaCache = null;
export async function schema() {
  if (!schemaCache) schemaCache = api('/api/schema').then((j) => Object.fromEntries(j.collections.map((c) => [c.name, c])));
  return schemaCache;
}

const todayIso = () => new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10);

// fields：要显示哪些字段（默认全部）；fixed：写死的值（比如 person_id），不显示
export async function form(name, { values = {}, fields = null, fixed = {}, submit = '保存', onDone, onCancel, compact = false } = {}) {
  const c = (await schema())[name];
  if (!c) return el('p', { class: 'hint' }, '没有权限或不存在');
  const inputs = {};
  const rows = [];
  for (const f of fields ? fields.map((name) => c.fields.find((f) => f.name === name)).filter(Boolean) : c.fields) {
    if (f.name in fixed || (fields && !fields.includes(f.name))) continue;
    const v = values[f.name] ?? (f.type === 'date' && f.name !== 'issued_on' && f.name !== 'balance_date' && f.name !== 'end_date' && f.name !== 'target_date' && f.name !== 'next_due' && f.name !== 'due' && f.name !== 'expires_on' && f.name !== 'warranty_until' && f.name !== 'resets_on' ? todayIso() : '');
    let input;
    if (f.type === 'longtext') input = el('textarea', { rows: compact ? 2 : 3, placeholder: f.hint || '' }, v);
    else if (f.type === 'choice') input = el('select', {}, el('option', { value: '' }, '— 请选择 —'), f.choices.map((x) => el('option', { value: x, selected: x === v || null }, x)));
    else if (f.type === 'bool') input = el('input', { type: 'checkbox', checked: v ? true : null });
    else if (f.type === 'ref') {
      input = el('select', {}, el('option', { value: '' }, '— 不关联 —'));
      api(`/api/c/${f.ref}?limit=500`).then((j) => {
        for (const it of j.items) input.append(el('option', { value: it.id, selected: String(it.id) === String(v) || null }, it.name || it.title || `#${it.id}`));
      }).catch(() => {});
    } else {
      const listId = f.suggest.length ? `dl-${name}-${f.name}` : null;
      input = el('input', {
        type: f.type === 'date' ? 'date' : f.type === 'number' || f.type === 'int' ? 'number' : 'text',
        step: f.type === 'number' ? 'any' : null,
        value: v,
        list: listId,
        placeholder: f.hint || null,
        required: f.required || null,
      });
      if (listId) rows.push(el('datalist', { id: listId }, f.suggest.map((x) => el('option', { value: x }))));
    }
    inputs[f.name] = { f, input };
    if (f.type === 'bool') {
      rows.push(el('label', { class: 'fld chk wide' },
        el('span', { class: 'chk-line' }, input, el('span', {}, f.label)),
        f.hint ? el('small', {}, f.hint) : null));
    } else {
      rows.push(el('label', { class: 'fld' + (f.type === 'longtext' ? ' wide' : '') },
        el('span', { class: 'fld-label' },
          f.label,
          f.required ? el('abbr', { class: 'req', title: '必填' }, ' *') : null,
          f.sealed ? el('span', { class: 'lock-badge', title: '加密存储' }, icon('lock')) : null),
        input,
        f.hint && f.type !== 'text' && f.type !== 'longtext' ? el('small', {}, f.hint) : null));
    }
  }
  const msg = el('p', { class: 'error', hidden: true });
  const btn = el('button', { class: 'btn', type: 'submit' }, submit);
  const cancelBtn = onCancel ? el('button', { class: 'btn quiet', type: 'button', onclick: onCancel }, '取消') : null;
  const node = el('form', {
    class: 'dform' + (compact ? ' compact' : ''),
    onsubmit: async (e) => {
      e.preventDefault();
      const data = { ...fixed };
      for (const [k, { f, input }] of Object.entries(inputs)) {
        if (f.type === 'bool') data[k] = input.checked;
        else if (input.value !== '' || values.id) data[k] = input.value;
      }
      btn.disabled = true;
      msg.hidden = true;
      try {
        const path = values.id ? `/api/c/${name}/${values.id}` : `/api/c/${name}`;
        const r = await api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
        toast(values.id ? '已保存修改' : '已记录');
        if (onDone) onDone(r.item);
        if (!values.id) node.reset();
      } catch (err) {
        msg.hidden = false;
        msg.textContent = err.message;
      } finally {
        btn.disabled = false;
      }
    },
  }, rows, el('div', { class: 'facts-row card-acts' }, btn, cancelBtn), msg);
  return node;
}

export async function remove(name, id) {
  const res = await api(`/api/c/${name}/${id}/delete`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  toast('已删除');
  return res;
}

// 折叠面板按钮：默认加号（新建类），改、看历史、导入之类传 { icon: 'pencil' | 'clock' | 'download' | 'refresh' | 'sparkles' }
export function collapsible(label, buildBody, { icon: iconName = 'plus' } = {}) {
  const body = el('div', { class: 'collapse-body', hidden: true });
  let built = false;
  const btn = el('button', {
    class: 'btn quiet collapse-trigger',
    type: 'button',
    'aria-expanded': 'false',
    onclick: async () => {
      const close = () => {
        body.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
      };
      if (!built) {
        const content = await buildBody(close);
        body.append(content, el('div', { class: 'collapse-foot' }, el('button', { class: 'linkish', type: 'button', onclick: close }, '收起面板')));
        built = true;
      }
      body.hidden = !body.hidden;
      btn.setAttribute('aria-expanded', String(!body.hidden));
    },
  }, icon(iconName), el('span', {}, label));
  return el('div', { class: 'collapse' }, btn, body);
}

export function itemActions(name, item, fields, label, onDone) {
  const editor = el('div', { class: 'inline-editor', hidden: true });
  let built = false;
  const closeEditor = () => { editor.hidden = true; };
  const editBtn = el('button', {
    class: 'act-pill',
    type: 'button',
    'data-rec': `${name}:${item.id}`,   // 搜索结果「回到来源」用它定位这一行（app.js focusRecord）
    onclick: async () => {
      if (!built) {
        editor.append(await form(name, {
          values: item,
          fields,
          submit: '保存修改',
          compact: true,
          onCancel: closeEditor,
          onDone: (res) => { closeEditor(); if (onDone) onDone(res); },
        }));
        built = true;
      }
      editor.hidden = !editor.hidden;
    },
  }, '编辑');
  const delBtn = el('button', {
    class: 'act-pill danger',
    type: 'button',
    onclick: async () => {
      if (!await confirmDialog(`删掉「${label}」？`, { confirm: '删除', destructive: true })) return;
      await remove(name, item.id);
      if (onDone) onDone();
    },
  }, '删除');
  return { btns: [el('span', { class: 'item-acts' }, editBtn, delBtn)], editor };
}

export { todayIso };
