// 角色卡目录：沿用设置布局，外部卡片只作为文字呈现，不执行其指令。
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';

const RECEIPT_STATUS = {
  delivered: ['已送达', 'is-ok'],
  held_paused: ['停用暂扣', 'is-warn'],
  archived_late: ['归档晚到', ''],
  silent: ['静默', ''],
};

export function createPersonasPanel({ onOpen } = {}) {
  const list = el('div', { class: 'sp-set-list' });
  const detail = el('section', { class: 'sp-set-sec', hidden: true });
  const notice = el('p', { class: 'sp-set-row-sub' });
  const message = el('p', { class: 'sp-set-msg', role: 'status', 'aria-live': 'polite' });
  let disposed = false;
  let selected = '';
  let availableCapabilities = [];
  const upload = el('input', { type: 'file', accept: '.json,application/json', hidden: true,
    onchange: async () => {
      const file = upload.files?.[0];
      if (!file) return;
      install.disabled = true;
      try {
        if (file.size > 65536) throw new Error('角色卡不能超过 64 KB');
        const card = JSON.parse(await file.text());
        await installCard(card);
      } catch (error) { message.textContent = error.message || '安装失败'; }
      finally { install.disabled = false; upload.value = ''; }
    } });
  const install = el('button', { type: 'button', class: 'btn quiet', onclick: () => upload.click() }, '安装角色卡');
  const node = el('div', { class: 'sp-set-stack' },
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '角色'), install),
      notice,
      upload, message, list), detail);

  async function installCard(card) {
    const result = await post('/api/persona-cards', card);
    selected = result.id;
    message.textContent = '角色卡已安装';
    await reload();
  }

  function show(card) {
    selected = card.id;
    detail.hidden = false;
    const labels = { description: '角色介绍', personality: '性格', scenario: '场景', first_mes: '开场白' };
    detail.replaceChildren(el('h2', {}, card.card.name));
    for (const [key, label] of Object.entries(labels)) {
      if (card.card[key]) detail.append(el('h3', { class: 'sp-set-row-title' }, label),
        el('p', { style: 'white-space:pre-wrap;overflow-wrap:anywhere' }, card.card[key]));
    }
    if (availableCapabilities.length) {
      let granted = new Set(Array.isArray(card.granted_capabilities) ? card.granted_capabilities : []);
      const capsRow = el('div', { class: 'sp-set-row-acts', style: 'flex-wrap:wrap;gap:6px;margin:8px 0 12px' });
      const paintCaps = () => {
        capsRow.replaceChildren(...availableCapabilities.map((cap) => {
          const on = granted.has(cap.id);
          return el('button', {
            type: 'button',
            class: 'sp-set-pill-btn',
            'aria-pressed': String(on),
            onclick: async (ev) => {
              const btn = ev.currentTarget;
              btn.disabled = true;
              const next = new Set(granted);
              if (on) next.delete(cap.id); else next.add(cap.id);
              try {
                const updated = await api(`/api/persona-cards/${card.id}/grants`, {
                  method: 'PUT',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ capabilities: [...next] }),
                });
                granted = new Set(Array.isArray(updated?.granted_capabilities) ? updated.granted_capabilities : [...next]);
                card.granted_capabilities = [...granted];
                paintCaps();
                toast(`${cap.label}${granted.has(cap.id) ? '已开启' : '已关闭'}`);
              } catch (err) {
                btn.disabled = false;
                toast(err?.message || '权限更新失败', 'error');
              }
            },
          }, cap.label);
        }));
      };
      paintCaps();
      detail.append(el('h3', { class: 'sp-set-row-title' }, '开放能力'), capsRow);
    }
    const receiptBody = el('div', { class: 'sp-set-fold-body' }, el('p', { class: 'hint' }, '展开后读取…'));
    let receiptsLoaded = false;
    const receiptsFold = el('details', { class: 'sp-set-fold', style: 'margin-bottom:12px' },
      el('summary', {}, el('span', {}, '最近调用回执')),
      receiptBody);
    receiptsFold.addEventListener('toggle', async () => {
      if (!receiptsFold.open || receiptsLoaded) return;
      receiptsLoaded = true;
      try {
        const res = await api(`/api/persona-cards/${card.id}/receipts`);
        const items = Array.isArray(res?.receipts) ? res.receipts : [];
        if (!items.length) {
          receiptBody.replaceChildren(el('p', { class: 'hint' }, '暂无调用回执。'));
          return;
        }
        receiptBody.replaceChildren(el('ul', { class: 'sp-set-list' }, ...items.slice(0, 20).map((r) => {
          const [statusLabel, statusTone] = RECEIPT_STATUS[r.status] || [r.status || '未知', ''];
          return el('li', { class: 'sp-set-row' },
            el('span', { class: 'sp-set-row-title' }, r.exec_ref || r.task_id || r.delivery_key),
            el('span', { class: 'sp-set-row-sub num' },
              el('span', { class: `sp-set-tag ${statusTone}` }, statusLabel),
              r.created_at ? clock(r.created_at) : ''));
        })));
      } catch (err) {
        receiptsLoaded = false;
        receiptBody.replaceChildren(el('p', { class: 'sp-set-err' }, err?.message || '回执读取失败'));
      }
    });
    detail.append(receiptsFold);
    const remove = el('button', { type: 'button', class: 'btn quiet', onclick: async () => {
      if (!await confirmDialog(`移除角色卡「${card.card.name}」？`, { detail: '已有对话记录会保留，但后续不再调用该角色。', confirm: '移除', destructive: true })) return;
      remove.disabled = true;
      try {
        await api(`/api/persona-cards/${card.id}`, { method: 'DELETE' });
        selected = '';
        detail.hidden = true;
        message.textContent = '角色卡已移除，对话保留';
        await reload();
      } catch (error) { remove.disabled = false; message.textContent = error.message || '移除失败'; }
    } }, '移除角色卡');
    detail.append(remove);
    for (const button of list.querySelectorAll('[aria-pressed]')) button.setAttribute('aria-pressed', String(button.dataset.card === selected));
  }
  async function reload() {
    try {
      const data = await api('/api/persona-cards');
      if (disposed) return;
      availableCapabilities = Array.isArray(data.available_capabilities) ? data.available_capabilities : [];
      notice.textContent = data.runtime_available ? '文字角色有独立对话，只能读取你明确共享的事实。' : '外部角色暂不开放对话。已安装的卡片可以查看或停用。';
      list.replaceChildren(el('div', { class: 'sp-set-row' },
        el('span', { class: 'sp-set-row-title' }, '小夏'), el('span', { class: 'sp-set-row-sub' }, '主对话')));
      if (data.runtime_available && data.cards.length === 0) {
        const sample = el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: async () => {
          sample.disabled = true;
          try { await installCard(await api('/static/space/shiori-card.json')); }
          catch (error) { sample.disabled = false; message.textContent = error.message || '安装失败'; }
        } }, '安装栞');
        list.append(el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' }, el('span', { class: 'sp-set-row-title' }, '栞'),
            el('span', { class: 'sp-set-row-sub' }, '喜欢看书和散步的图书管理员')), sample));
      }
      for (const card of data.cards) {
        const view = el('button', { type: 'button', class: 'sp-set-pill-btn', 'data-card': card.id,
          'aria-pressed': String(card.id === selected), onclick: () => show(card) }, '查看');
        const start = data.runtime_available ? el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: async () => {
          start.disabled = true;
          try { const result = await post(`/api/persona-cards/${card.id}/select`); onOpen?.(); location.hash = `#/space/talk?thread=${result.thread_id}`; }
          catch (error) { start.disabled = false; toast(error.message || '打开失败', 'error'); }
        } }, '对话') : null;
        const isPaused = card.status === 'paused';
        const toggleStatus = el('button', { type: 'button', class: 'sp-set-pill-btn',
          onclick: async () => {
            toggleStatus.disabled = true;
            try {
              if (isPaused) {
                await post(`/api/persona-cards/${card.id}/resume`);
                toast(`已重新启用「${card.card.name}」`);
              } else {
                await post(`/api/persona-cards/${card.id}/pause`);
                toast(`已停用「${card.card.name}」`);
              }
              await reload();
            } catch (error) { toggleStatus.disabled = false; toast(error.message || (isPaused ? '启用失败' : '停用失败'), 'error'); }
          } }, isPaused ? '启用' : '停用');
        list.append(el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' }, el('span', { class: 'sp-set-row-title' }, card.card.name),
            el('span', { class: 'sp-set-row-sub' }, isPaused ? '已停用' : card.status === 'active' ? '已启用' : '已安装')),
          el('div', { class: 'sp-set-row-acts' }, view, start, toggleStatus)));
        if (selected === card.id) show(card);
      }
    } catch (error) { if (!disposed) message.textContent = error.message || '角色卡暂时无法读取'; }
  }
  reload();
  return { node, cleanup: () => { disposed = true; } };
}
