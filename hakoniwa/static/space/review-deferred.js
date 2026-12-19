import { el } from '../lib.js';

const moduleUrl = new URL('./review-view.js', import.meta.url);
const revision = new URL(import.meta.url).searchParams.get('v');
if (revision) moduleUrl.searchParams.set('v', revision);

// 只有进复盘才加载页面代码；切走之后，迟到的加载不得替换当前页面或提前取复盘数据。
export function createDeferredReviewView({ onMounted, ...options }) {
  const status = el('p', { class: 'sp-muted-note', role: 'status' }, '正在打开复盘…');
  const retry = el('button', { type: 'button', class: 'sp-btn sp-btn-tonal', hidden: true, onclick: () => start() }, '重试打开复盘');
  const placeholder = el('section', { class: 'sp-rev-posture', 'aria-label': '复盘', 'data-review-loading': '1' }, status, retry);
  let factory = null, view = null, inflight = false, disposed = false, failures = 0;
  let latest = {};

  function mount() {
    if (disposed || !factory || view || !placeholder.isConnected) return;
    const returnFocus = placeholder.contains(document.activeElement);
    view = factory(options);
    placeholder.replaceWith(view.root);
    if (returnFocus) { view.root.tabIndex = -1; view.root.focus({ preventScroll: true }); }
    view.reveal(latest);
    onMounted?.();
  }

  function start() {
    if (disposed || inflight || view) return;
    inflight = true;
    if (document.activeElement === retry) { placeholder.tabIndex = -1; placeholder.focus({ preventScroll: true }); }
    retry.hidden = true;
    status.textContent = '正在打开复盘…';
    const bundled = typeof document !== 'undefined' && Boolean(document.getElementById('hk-dist-manifest'));
    const url = new URL(moduleUrl);
    if (failures) url.searchParams.set('retry', String(failures));
    (bundled ? import('./review-view.js') : import(url.href)).then(module => {
      factory = module.createReviewView;
      if (typeof factory !== 'function') throw new Error('Review module missing');
      mount();
    }).catch(() => {
      factory = null;
      failures += 1;
      status.textContent = '复盘没加载出来';
      retry.hidden = false;
    }).finally(() => { inflight = false; });
  }

  function queue(extra) {
    if (disposed) return false;
    latest = extra;
    if (factory) queueMicrotask(mount);
    else if (!failures) start();
    return false;
  }

  return {
    get root() { return view?.root || placeholder; },
    reveal(extra = {}) { return view ? view.reveal(extra) : queue(extra); },
    openTarget(extra = {}) { return view ? view.openTarget(extra) : queue(extra); },
    refresh() { view?.refresh(); },
    getTalkContext() { return view?.getTalkContext(); },
    dispose() { disposed = true; view?.dispose(); },
  };
}
