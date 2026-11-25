// 伴侣顺手回答形式：一句话 + 最多三个能直接执行的选项（用户 2026-11-10 决定，ACT-503 扩展至四域与全局单槽互斥）。
// 选项是数据：{label, action, arg?, confirm?}。can(action) 说这个动作这里做不做得了，做不了的不画按钮。
// 普通改动点了原地生效并带「撤销」；关键字段改动（带 confirm 或返回 needs_confirm）原地做一次二步确认。
// 全局单槽互斥锁（acquireProactiveSlot）：保证全屏同一时刻最多只挂一条主动提议（.nj-offer 与 .say-whisper 绝不同屏打架）。
import { el } from '../lib.js';

let activeProactiveSlot = null;

export function acquireProactiveSlot(owner, { priority = 1, onPreempt = null } = {}) {
  const id = String(owner || '').trim();
  if (!id) return false;
  if (!activeProactiveSlot || activeProactiveSlot.owner === id) {
    activeProactiveSlot = { owner: id, priority, onPreempt };
    return true;
  }
  if (priority > activeProactiveSlot.priority && typeof activeProactiveSlot.onPreempt === 'function') {
    const prev = activeProactiveSlot;
    activeProactiveSlot = null;
    try { prev.onPreempt(); } catch { /* ignore */ }
    activeProactiveSlot = { owner: id, priority, onPreempt };
    return true;
  }
  return false;
}

export function releaseProactiveSlot(owner) {
  const id = String(owner || '').trim();
  if (id && activeProactiveSlot && activeProactiveSlot.owner === id) {
    activeProactiveSlot = null;
    if (typeof window !== 'undefined' && typeof CustomEvent === 'function') {
      queueMicrotask(() => {
        if (!activeProactiveSlot) {
          try { window.dispatchEvent(new CustomEvent('hk-proactive-slot-change')); } catch { /* ignore */ }
        }
      });
    }
  }
}

export function getActiveProactiveSlot() {
  return activeProactiveSlot
    ? { owner: activeProactiveSlot.owner, priority: activeProactiveSlot.priority }
    : null;
}

export function buildOffer({
  can,
  act,
  restore,
  mute,
  onChat = null,
  dismiss = null,
  slotOwner = '',
  slotPriority = 1,
}) {
  const line = el('p', { class: 'nj-offer-line' });
  const row = el('div', { class: 'nj-offer-options' });
  const root = el('div', { class: 'nj-offer', role: 'status', hidden: true }, line, row);
  let key = '';
  let lastState = {};
  let pendingConfirm = null;

  async function run(button, fn) {
    for (const b of row.querySelectorAll('button')) b.disabled = true;
    try {
      await fn();
    } finally {
      if (button.isConnected) {
        for (const b of row.querySelectorAll('button')) b.disabled = false;
      }
    }
  }

  function renderConfirm(conf) {
    pendingConfirm = conf;
    key = `confirm:${conf.action}:${conf.arg || ''}:${conf.prompt}`;
    root.hidden = false;
    line.textContent = conf.prompt;
    row.replaceChildren(
      el('button', {
        type: 'button',
        class: 'nj-offer-option is-confirm',
        onclick: (e) => run(e.currentTarget, async () => {
          pendingConfirm = null;
          await act(conf.action, conf.arg, true);
        }),
      }, `确认${conf.label || '执行'}`),
      el('button', {
        type: 'button',
        class: 'nj-offer-mute',
        onclick: () => {
          pendingConfirm = null;
          key = '';
          update(lastState);
        },
      }, '取消'),
    );
    row.hidden = false;
  }

  async function invokeOption(opt) {
    if (opt.confirm) {
      renderConfirm({ action: opt.action, arg: opt.arg, label: opt.label, prompt: opt.confirm });
      return;
    }
    const res = await act(opt.action, opt.arg, false);
    if (res && res.needs_confirm) {
      renderConfirm({
        action: opt.action,
        arg: res.arg ?? opt.arg,
        label: opt.label,
        prompt: res.confirm_prompt || `确认执行「${opt.label}」？`,
      });
    }
  }

  function update(state = {}) {
    lastState = state || {};
    pendingConfirm = null;
    const { offer = null, result = '', canRestore = false, thinking = false } = lastState;
    const options = result ? [] : (offer?.options || []).filter((o) => o && o.label && can(o.action)).slice(0, 3);
    const text = result || offer?.line || (thinking ? '…' : '');
    if (!text) {
      if (slotOwner) releaseProactiveSlot(slotOwner);
      key = '';
      root.hidden = true;
      line.textContent = '';
      row.replaceChildren();
      row.hidden = true;
      return;
    }
    if (slotOwner) {
      const ok = acquireProactiveSlot(slotOwner, {
        priority: slotPriority,
        onPreempt: () => {
          key = '';
          root.hidden = true;
          line.textContent = '';
          row.replaceChildren();
          row.hidden = true;
        },
      });
      if (!ok) {
        key = '';
        root.hidden = true;
        return;
      }
    }
    const mutable = Boolean(!result && offer?.mutable && mute);
    const chatable = Boolean(!result && offer?.line && onChat);
    const dismissible = Boolean(!result && offer?.line && dismiss);
    const next = JSON.stringify([text, options, canRestore, mutable, chatable, dismissible]);
    if (next === key) return;
    key = next;
    root.hidden = false;
    line.textContent = text;
    row.replaceChildren(
      ...options.map((o) => el('button', {
        type: 'button',
        class: 'nj-offer-option',
        onclick: (e) => run(e.currentTarget, () => invokeOption(o)),
      }, o.label)),
      ...(result && canRestore ? [el('button', { type: 'button', class: 'nj-offer-option', onclick: (e) => run(e.currentTarget, restore) }, '撤销')] : []),
      ...(chatable ? [el('button', { type: 'button', class: 'nj-offer-chat', onclick: () => onChat(offer) }, '接着聊 ›')] : []),
      ...(dismissible ? [el('button', { type: 'button', class: 'nj-offer-mute', onclick: () => dismiss(offer) }, '不用')] : []),
      ...(mutable ? [el('button', { type: 'button', class: 'nj-offer-mute', onclick: () => mute() }, '别再提这个')] : []),
    );
    row.hidden = !row.children.length;
  }

  function release() {
    if (slotOwner) releaseProactiveSlot(slotOwner);
  }

  return { root, update, release, hasPendingConfirm: () => Boolean(pendingConfirm) };
}
