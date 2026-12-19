// 主页手头工具（Mini-PageKit）：宿主原生渲染 6 类声明式组件（checklist / countdown / metrics / compare / schedule / board），
// 不进 iframe，双向状态经 sanctuary_kv 持久化供虹夏回读，支持带防重锁的快捷对话动作。
import { el, toast } from '../lib.js';
import * as spaceApi from './space-api.js';

const KV_STATE = 'kit_state';
const WIDGET_TYPES = new Set(['checklist', 'countdown', 'metrics', 'compare', 'schedule', 'board']);

function parseState(raw) {
  if (!raw) return {};
  try {
    const v = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return v && typeof v === 'object' ? v : {};
  } catch {
    return {};
  }
}

async function loadState(idOrSlug) {
  if (typeof spaceApi.sanctuaryKvGet !== 'function') return {};
  try {
    return parseState(await spaceApi.sanctuaryKvGet(idOrSlug, KV_STATE));
  } catch {
    return {};
  }
}

function mergeState(current, changes) {
  const merged = { ...current };
  for (const [key, value] of Object.entries(changes)) {
    if (key === 'added') merged.added = [...(current?.added || []), ...value];
    else if (value && typeof value === 'object') merged[key] = mergeState(current?.[key], value);
    else merged[key] = value;
  }
  return merged;
}

function renderMetricsNodes(spec) {
  const items = Array.isArray(spec.items) ? spec.items : [];
  return el('div', { class: 'sp-kit-metrics' }, ...items.map((m) => {
    const toneCls = m.tone === 'up' ? ' is-up' : (m.tone === 'down' ? ' is-down' : '');
    const sub = [m.delta, m.hint].filter(Boolean).join(' · ');
    return el('div', { class: 'sp-kit-metric' },
      el('span', { class: 'sp-kit-metric-label' }, m.label || ''),
      el('strong', { class: `sp-kit-metric-val${toneCls}` }, m.value || ''),
      sub ? el('span', { class: 'sp-kit-metric-sub' }, sub) : null,
    );
  }));
}

function makeKitItemId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `u_${crypto.randomUUID()}`;
  }
  return `u_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function renderChecklistSection(host, spec, getSecState, onUpdate) {
  const baseItems = Array.isArray(spec.items) ? spec.items : [];
  const initState = getSecState() || {};
  let checked = initState.checked && typeof initState.checked === 'object' ? { ...initState.checked } : {};
  let added = Array.isArray(initState.added) ? [...initState.added] : [];

  const subEl = el('p', { class: 'sp-kit-sub' });
  const listEl = el('div', { class: 'sp-kit-list' });
  let addInput = null;
  let addRow = null;

  if (spec.allow_add) {
    let composing = false;
    addInput = el('input', {
      type: 'text',
      class: 'sp-kit-add-input',
      placeholder: '+ 临时加一项…',
      maxlength: '80',
      'aria-label': '新增清单条目',
      oncompositionstart: () => { composing = true; },
      oncompositionend: () => { composing = false; },
      onkeydown: async (ev) => {
        if (composing || ev.isComposing || ev.keyCode === 229) return;
        if (ev.key !== 'Enter') return;
        ev.preventDefault();
        await addCurrent();
      },
    });
    async function addCurrent() {
      const text = String(addInput.value || '').trim().slice(0, 80);
      if (!text) return;
      const item = { id: makeKitItemId(), label: text };
      added = [...added, item];
      addInput.value = '';
      paint();
      addInput.focus({ preventScroll: true });
      const ok = await onUpdate({ added: [item] });
      if (ok === false) {
        const auth = getSecState() || {};
        added = Array.isArray(auth.added) ? [...auth.added] : [];
        if (!addInput.value) addInput.value = text;
        paint();
      }
    }
    addRow = el('div', { class: 'sp-kit-add-row' },
      addInput,
      el('button', { type: 'button', class: 'sp-kit-ghost', onclick: addCurrent }, '加上'),
    );
  }

  function paint() {
    const prevCheckId = document.activeElement instanceof HTMLInputElement
      && listEl.contains(document.activeElement)
      ? document.activeElement.dataset.kitCheckId
      : '';
    const all = [...baseItems, ...added];
    const remaining = all.filter((it) => !checked[it.id]).length;
    subEl.textContent = remaining ? `还剩 ${remaining} 项` : '都勾完了';
    const rows = all.map((it) => {
      const done = Boolean(checked[it.id]);
      const meta = [it.qty, it.note].filter(Boolean).join(' · ');
      return el('label', { class: `sp-kit-row${done ? ' is-done' : ''}` },
        el('input', {
          type: 'checkbox',
          checked: done,
          'data-kit-check-id': String(it.id),
          'aria-label': it.label,
          onchange: async (ev) => {
            const value = Boolean(ev.target.checked);
            checked[it.id] = value;
            paint();
            const ok = await onUpdate({ checked: { [it.id]: value } });
            if (ok === false) {
              const auth = getSecState() || {};
              checked[it.id] = Boolean(auth.checked?.[it.id]);
              paint();
            }
          },
        }),
        el('span', { class: 'sp-kit-row-body' },
          el('span', { class: 'sp-kit-row-label' }, it.label),
          meta ? el('span', { class: 'sp-kit-row-meta' }, meta) : null,
        ),
      );
    });
    listEl.replaceChildren(...rows);
    if (prevCheckId) {
      const target = [...listEl.querySelectorAll('input[data-kit-check-id]')].find((n) => n.dataset.kitCheckId === prevCheckId);
      target?.focus({ preventScroll: true });
    }
  }
  host.replaceChildren(...[subEl, listEl, addRow].filter(Boolean));
  paint();
}

function renderCompareSection(host, spec, getSecState, onUpdate) {
  const options = Array.isArray(spec.options) ? spec.options : [];
  const allowPick = spec.allow_pick !== false;
  const initState = getSecState() || {};
  let selected = typeof initState.selected === 'string' ? initState.selected : '';

  function paint() {
    nodes.forEach((node, i) => {
      const picked = Boolean(selected && selected === options[i].id);
      node.classList.toggle('is-picked', picked);
      if (allowPick) node.setAttribute('aria-checked', String(picked));
    });
  }
  async function pick(id) {
    selected = selected === id ? '' : id;
    paint();
    if (await onUpdate({ selected }) === false) {
      const auth = getSecState() || {};
      selected = typeof auth.selected === 'string' ? auth.selected : '';
      paint();
    }
  }
  const nodes = options.map((opt) => {
    const pros = Array.isArray(opt.pros) ? opt.pros : [];
    const cons = Array.isArray(opt.cons) ? opt.cons : [];
    const link = opt.url ? el('a', {
      class: 'sp-kit-opt-link',
      href: opt.url,
      target: '_blank',
      rel: 'noopener noreferrer',
      onclick: (ev) => ev.stopPropagation(),
    }, '打开链接 ↗') : null;
    return el('div', {
      class: 'sp-kit-opt',
      role: allowPick ? 'radio' : undefined,
      tabindex: allowPick ? '0' : undefined,
      onclick: () => { if (allowPick) void pick(opt.id); },
      onkeydown: (ev) => {
        if (!allowPick || ev.target !== ev.currentTarget || (ev.key !== 'Enter' && ev.key !== ' ')) return;
        ev.preventDefault();
        if (!ev.repeat) void pick(opt.id);
      },
    },
      el('div', { class: 'sp-kit-opt-head' },
        el('span', { class: 'sp-kit-opt-title' },
          allowPick ? el('span', { class: 'sp-kit-opt-dot', 'aria-hidden': 'true' }) : null,
          opt.title || '',
          opt.badge ? el('span', { class: 'sp-kit-opt-badge' }, opt.badge) : null,
        ),
        opt.price ? el('span', { class: 'sp-kit-opt-price' }, opt.price) : null,
      ),
      opt.note ? el('span', { class: 'sp-kit-row-meta' }, opt.note) : null,
      (pros.length || cons.length) ? el('div', { class: 'sp-kit-opt-points' },
        ...pros.map((p) => el('span', { class: 'sp-kit-opt-pro' }, `+ ${p}`)),
        ...cons.map((c) => el('span', { class: 'sp-kit-opt-con' }, `− ${c}`)),
      ) : null,
      link,
    );
  });
  host.replaceChildren(el('div', { class: 'sp-kit-compare', role: allowPick ? 'radiogroup' : undefined }, ...nodes));
  paint();
}

function renderScheduleSection(host, spec, getSecState, onUpdate) {
  const blocks = Array.isArray(spec.blocks) ? spec.blocks : [];
  const initState = getSecState() || {};
  let done = initState.done && typeof initState.done === 'object' ? { ...initState.done } : {};

  function paint() {
    const rows = blocks.map((b) => {
      const isDone = Boolean(done[b.id]);
      return el('button', {
        type: 'button',
        class: `sp-kit-sched-row${isDone ? ' is-done' : ''}`,
        'aria-pressed': String(isDone),
        onclick: async () => {
          done[b.id] = !isDone;
          paint();
          if (await onUpdate({ done: { [b.id]: !isDone } }) === false) {
            const auth = getSecState() || {};
            done[b.id] = Boolean(auth.done?.[b.id]);
            paint();
          }
        },
      },
        el('span', { class: 'sp-kit-sched-time' }, b.time || '—'),
        el('span', { class: 'sp-kit-row-body' },
          el('span', { class: 'sp-kit-row-label' }, b.title || ''),
          b.note ? el('span', { class: 'sp-kit-row-meta' }, b.note) : null,
        ),
      );
    });
    host.replaceChildren(el('div', { class: 'sp-kit-list' }, ...rows));
  }
  paint();
}

function renderCountdownSection(host, spec, nsState, onUpdate, registerCleanup) {
  const total = Math.max(1, Number(spec.seconds) || 60);
  let remaining = Number.isFinite(Number(nsState.remaining))
    ? Math.max(0, Math.floor(Number(nsState.remaining))) : total;
  let deadline = null;
  let timer = null;
  const time = el('div', { class: 'sp-kit-count', role: 'timer', 'aria-live': 'off' });
  const status = el('span', { class: 'sp-kit-count-status', role: 'status' });
  const primary = el('button', { type: 'button', class: 'sp-kit-primary', onclick: () => {
    if (deadline !== null) {
      tick();
      if (deadline !== null) {
        stop();
        paint();
        void onUpdate({ remaining });
      }
      return;
    }
    deadline = Date.now() + remaining * 1000;
    status.textContent = '';
    timer = setInterval(tick, 1000);
    paint();
  } });
  const reset = el('button', { type: 'button', class: 'sp-kit-ghost', onclick: () => {
    stop();
    remaining = total;
    status.textContent = '';
    paint();
    void onUpdate({ remaining });
  } }, '重置');

  function stop() {
    deadline = null;
    if (timer !== null) { clearInterval(timer); timer = null; }
  }
  function paint() {
    const done = remaining <= 0;
    const label = done ? '到了' : `${String(Math.floor(remaining / 60)).padStart(2, '0')}:${String(remaining % 60).padStart(2, '0')}`;
    if (time.textContent !== label) time.textContent = label;
    const action = deadline !== null ? '暂停' : (done ? '已到' : '开始');
    if (primary.textContent !== action) primary.textContent = action;
    if (done && document.activeElement === primary) reset.focus({ preventScroll: true });
    primary.disabled = done;
  }
  function tick() {
    if (deadline === null) return;
    remaining = Math.min(remaining, Math.max(0, Math.ceil((deadline - Date.now()) / 1000)));
    if (remaining === 0) {
      stop();
      status.textContent = '倒计时结束';
      void onUpdate({ remaining: 0 });
    }
    paint();
  }

  document.addEventListener('visibilitychange', tick);
  registerCleanup(() => { stop(); document.removeEventListener('visibilitychange', tick); });
  host.replaceChildren(
    ...(spec.label ? [el('p', { class: 'sp-kit-sub' }, spec.label)] : []),
    time, status, el('div', { class: 'sp-kit-actions' }, primary, reset),
  );
  paint();
}

function renderActionsBar(actions, context, onAskNijika) {
  if (!Array.isArray(actions) || !actions.length || typeof onAskNijika !== 'function') return null;
  let busy = false;
  return el('div', { class: 'sp-kit-action-bar' }, ...actions.map((act, idx) => el('button', {
    type: 'button',
    class: idx === 0 ? 'sp-kit-primary' : 'sp-kit-ghost',
    onclick: async (ev) => {
      if (busy) return;
      busy = true;
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        await onAskNijika({ ...context, prompt: act.prompt, focusInput: true });
      } finally {
        busy = false;
        btn.disabled = false;
      }
    },
  }, act.label)));
}

/**
 * @returns {{ root: HTMLElement, dispose: () => void, slug: string }}
 */
export function createDeskKitWidget(creation, { onAskNijika = null } = {}) {
  const wtype = String(creation.widget_type || '').toLowerCase();
  const spec = creation.widget_spec || {};
  const root = el('section', {
    class: 'sp-kit-widget',
    'data-widget-type': wtype,
    'data-slug': creation.slug || '',
    'aria-label': spec.title || creation.title || '手头工具',
  });
  let context = null;
  let disposed = false;
  const cleanups = [];
  const idOrSlug = creation.id || creation.slug;

  const ready = (async () => {
    let state = await loadState(idOrSlug);
    if (disposed) return;

    context = { readKitSnapshot: () => ({id: creation.id, slug: creation.slug, version: creation.version, state: structuredClone(state)}),
        area: '台面', title: spec.title || creation.title || '手头工具', scope: { area: 'desk', object: `kit:${creation.slug}` } };
    const focus = () => root.dispatchEvent(new CustomEvent("hakoniwa:kit-focus", {bubbles: true, detail: context}));
    root.addEventListener("click", focus);
    root.addEventListener("focusin", focus);
    let committedState = structuredClone(state);
    const pendingOps = [];
    const recomputeState = () => {
      let next = structuredClone(committedState);
      for (const op of pendingOps) next = mergeState(next, op.changes);
      state = next;
    };
    let pendingSave = Promise.resolve(true);
    const persist = (changes) => {
      if (disposed) return Promise.resolve(false);
      const op = { changes };
      pendingOps.push(op);
      recomputeState();
      const value = JSON.stringify(changes);
      // 同一页面的连续动作按点击顺序送达，尤其是对同一项先勾再取消；失败时只回滚该次变更并保留其他成功项。
      const run = pendingSave
        .catch(() => true)
        .then(() => spaceApi.sanctuaryKvSet(idOrSlug, KV_STATE, value))
        .then(() => {
          const i = pendingOps.indexOf(op);
          if (i >= 0) pendingOps.splice(i, 1);
          committedState = mergeState(committedState, changes);
          recomputeState();
          return true;
        })
        .catch(() => {
          const i = pendingOps.indexOf(op);
          if (i >= 0) pendingOps.splice(i, 1);
          recomputeState();
          toast('没存上，请再试一次', 'error');
          return false;
        });
      pendingSave = run;
      return run;
    };

    const head = el('header', { class: 'sp-kit-head' },
      el('h2', { class: 'sp-kit-title' }, spec.title || creation.title || '手头工具'),
      spec.subtitle ? el('p', { class: 'sp-kit-sub' }, spec.subtitle) : null,
    );

    const bodyHost = el('div', { class: 'sp-kit-body' });
    const registerCleanup = (fn) => { if (typeof fn === 'function') cleanups.push(fn); };

    if (wtype === 'board') {
      const sections = Array.isArray(spec.sections) ? spec.sections : [];
      const secWrap = el('div', { class: 'sp-kit-board' });
      for (const sec of sections) {
        const secEl = el('div', { class: 'sp-kit-section', 'data-sec-type': sec.type });
        if (sec.title) secEl.append(el('h3', { class: 'sp-kit-sec-title' }, sec.title));
        const inner = el('div');
        const getSecState = () => (state.sections && state.sections[sec.id]) || {};
        const updateSec = (changes) => persist({ sections: { [sec.id]: changes } });
        if (sec.type === 'metrics') inner.append(renderMetricsNodes(sec));
        else if (sec.type === 'checklist') renderChecklistSection(inner, sec, getSecState, updateSec);
        else if (sec.type === 'compare') renderCompareSection(inner, sec, getSecState, updateSec);
        else if (sec.type === 'schedule') renderScheduleSection(inner, sec, getSecState, updateSec);
        else if (sec.type === 'note') inner.append(el('p', { class: 'sp-kit-note' }, sec.text || ''));
        secEl.append(inner);
        secWrap.append(secEl);
      }
      bodyHost.append(secWrap);
    } else if (wtype === 'metrics') {
      bodyHost.append(renderMetricsNodes(spec));
    } else if (wtype === 'compare') {
      renderCompareSection(bodyHost, spec, () => state, persist);
    } else if (wtype === 'schedule') {
      renderScheduleSection(bodyHost, spec, () => state, persist);
    } else if (wtype === 'countdown') {
      renderCountdownSection(bodyHost, spec, state, persist, registerCleanup);
    } else {
      renderChecklistSection(bodyHost, spec, () => state, persist);
    }

    const actionBar = renderActionsBar(
      spec.actions,
      context,
      onAskNijika,
    );
    root.replaceChildren(...[head, bodyHost, actionBar].filter(Boolean));
  })();

  return {
    root,
    ready,
    getContext: () => context,
    slug: creation.slug,
    dispose() {
      disposed = true;
      for (const fn of cleanups) {
        try { fn(); } catch { /* noop */ }
      }
      root.remove();
    },
  };
}

export function isDeskKitCreation(c) {
  return Boolean(c && WIDGET_TYPES.has(String(c.widget_type || '').toLowerCase()));
}
