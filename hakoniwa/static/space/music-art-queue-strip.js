import { el } from '../lib.js';

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

export function createArtQueueStrip(refresh, focusAfterEmpty = () => null) {
  let open = false, latest = [], cancel = null, error = '';
  const entries = new Map();
  const root = el('div', { class: 'spm-pop-queue', hidden: true });
  const label = el('span');
  const head = el('button', { type:'button', class:'spm-pop-q-head', 'aria-expanded':'false',
    onclick: () => { open = !open; paint(); },
  }, el('span', { class:'spm-q-dot', 'aria-hidden':'true' }), label);
  const errorNode = el('div', { class:'spm-pop-q-err', role:'status', hidden:true });
  root.append(head,errorNode);

  function makeEntry(id) {
    const title = el('span', { class:'spm-pop-q-title' });
    const state = el('span', { class:'spm-pop-q-state' });
    let canceling = false;
    const stop = el('button', { type:'button', class:'spm-pop-q-cancel', onclick: async () => {
      if (!cancel || canceling) return;
      canceling = true;
      // Disabled controls surrender focus before the server replies.
      stop.setAttribute('aria-disabled', 'true');
      try { await cancel(id); }
      finally {
        canceling = false;
        stop.removeAttribute('aria-disabled');
        refresh();
      }
    } }, '取消');
    return { node:el('div', { class:'spm-pop-q-row' }, el('div', { class:'spm-pop-q-main' }, title, state), stop),
      title, state, stop };
  }

  function paint() {
    const focused = document.activeElement;
    const focusInQueue = root.contains(focused);
    let restoreFocus = focusInQueue && !latest.length;
    root.hidden = !latest.length && !error;
    head.hidden = !latest.length;
    if (head.getAttribute('aria-expanded') !== String(open)) head.setAttribute('aria-expanded', String(open));
    const total = latest.reduce((sum, q) => sum + Math.max(1, Number(q.count) || 1), 0);
    text(label, `正在画 ${total} 张 · ${open ? '收起' : '查看'}`);
    errorNode.hidden = Boolean(latest.length || !error);
    if (error) { text(errorNode, `上次未画成：${error}`); errorNode.title = error; }
    const wanted = new Set(open ? latest.map(q => q.id) : []);
    for (const [id, item] of entries) if (!wanted.has(id)) {
      if (item.node.contains(focused)) restoreFocus = true;
      item.node.remove();
      entries.delete(id);
    }
    if (restoreFocus && root.isConnected) (latest.length ? head : focusAfterEmpty())?.focus({ preventScroll:true });
    if (!open) return;
    let previous = errorNode;
    for (const q of latest) {
      let item = entries.get(q.id);
      if (!item) { item = makeEntry(q.id); entries.set(q.id, item); }
      if (previous.nextSibling !== item.node) previous.after(item.node);
      previous = item.node;
      text(item.title, `${q.form_label ? q.form_label + ' · ' : ''}${q.label || '曲绘'}${Number(q.count) > 1 ? ` ×${q.count}` : ''}${q.note ? ` · ${q.note}` : ''}`);
      text(item.state, q.state === 'running' ? '正在绘制…' : q.state === 'queued' ? '画桌排队中' : '构思分镜中…');
      item.stop.hidden = !cancel;
    }
  }

  return { root, update(rows, message, onCancel) {
    latest = rows;
    error = String(message || '').trim();
    cancel = onCancel;
    paint();
  } };
}
