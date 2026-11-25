// 主页手头工具：宿主原生渲染组件库（checklist / countdown），不进 iframe。
import { el, toast } from '../lib.js';
import * as spaceApi from './space-api.js';

const KV_STATE = 'kit_state';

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
    const raw = await spaceApi.sanctuaryKvGet(idOrSlug, KV_STATE);
    return parseState(raw);
  } catch {
    return {};
  }
}

async function saveState(idOrSlug, state) {
  if (typeof spaceApi.sanctuaryKvSet !== 'function') return;
  await spaceApi.sanctuaryKvSet(idOrSlug, KV_STATE, JSON.stringify(state));
}

function renderChecklist(root, creation, state, persist) {
  const spec = creation.widget_spec || {};
  const items = Array.isArray(spec.items) ? spec.items : [];
  const checked = state.checked && typeof state.checked === 'object' ? { ...state.checked } : {};

  function paint() {
    const remaining = items.filter((it) => !checked[it.id]).length;
    const rows = items.map((it) => {
      const done = Boolean(checked[it.id]);
      const meta = [it.qty, it.note].filter(Boolean).join(' · ');
      return el('label', { class: `sp-kit-row${done ? ' is-done' : ''}` },
        el('input', {
          type: 'checkbox',
          checked: done,
          'aria-label': it.label,
          onchange: async (ev) => {
            checked[it.id] = Boolean(ev.target.checked);
            await persist({ checked });
            paint();
          },
        }),
        el('span', { class: 'sp-kit-row-body' },
          el('span', { class: 'sp-kit-row-label' }, it.label),
          meta ? el('span', { class: 'sp-kit-row-meta' }, meta) : null,
        ),
      );
    });

    root.replaceChildren(
      el('header', { class: 'sp-kit-head' },
        el('h2', { class: 'sp-kit-title' }, spec.title || creation.title || '清单'),
        el('p', { class: 'sp-kit-sub' }, remaining ? `还剩 ${remaining} 项` : '都勾完了'),
      ),
      el('div', { class: 'sp-kit-list' }, ...rows),
    );
  }
  paint();
  return () => {};
}

function renderCountdown(root, creation, state, persist) {
  const spec = creation.widget_spec || {};
  const total = Math.max(1, Number(spec.seconds) || 60);
  let remaining = Number.isFinite(Number(state.remaining))
    ? Math.max(0, Math.floor(Number(state.remaining)))
    : total;
  let running = false;
  let timer = null;

  function fmt(sec) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function stop() {
    running = false;
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function paint() {
    const done = remaining <= 0;
    root.replaceChildren(
      el('header', { class: 'sp-kit-head' },
        el('h2', { class: 'sp-kit-title' }, spec.title || creation.title || '倒计时'),
        spec.label ? el('p', { class: 'sp-kit-sub' }, spec.label) : null,
      ),
      el('div', { class: 'sp-kit-count', 'aria-live': 'polite' }, done ? '到了' : fmt(remaining)),
      el('div', { class: 'sp-kit-actions' },
        el('button', {
          type: 'button',
          class: 'sp-kit-primary',
          disabled: done,
          onclick: async () => {
            if (running) {
              stop();
              await persist({ remaining });
              paint();
              return;
            }
            running = true;
            paint();
            timer = setInterval(async () => {
              remaining = Math.max(0, remaining - 1);
              if (remaining <= 0) {
                stop();
                await persist({ remaining: 0 });
              }
              paint();
            }, 1000);
          },
        }, running ? '暂停' : (done ? '已到' : '开始')),
        el('button', {
          type: 'button',
          class: 'sp-kit-ghost',
          onclick: async () => {
            stop();
            remaining = total;
            await persist({ remaining: total });
            paint();
          },
        }, '重置'),
      ),
    );
  }

  paint();
  return () => stop();
}

/**
 * @returns {{ root: HTMLElement, dispose: () => void, slug: string }}
 */
export function createDeskKitWidget(creation) {
  const root = el('section', {
    class: 'sp-kit-widget',
    'data-widget-type': creation.widget_type || '',
    'data-slug': creation.slug || '',
    'aria-label': creation.title || '手头工具',
  });
  let disposed = false;
  let teardown = null;
  const idOrSlug = creation.id || creation.slug;

  (async () => {
    const state = await loadState(idOrSlug);
    if (disposed) return;
    const persist = async (next) => {
      if (disposed) return;
      try {
        await saveState(idOrSlug, next);
      } catch {
        toast('没存上，请再试一次', 'error');
      }
    };
    if (creation.widget_type === 'countdown') {
      teardown = renderCountdown(root, creation, state, persist);
    } else {
      teardown = renderChecklist(root, creation, state, persist);
    }
  })();

  return {
    root,
    slug: creation.slug,
    dispose() {
      disposed = true;
      if (typeof teardown === 'function') teardown();
      root.remove();
    },
  };
}

export function isDeskKitCreation(c) {
  return Boolean(c && (c.widget_type === 'checklist' || c.widget_type === 'countdown'));
}
