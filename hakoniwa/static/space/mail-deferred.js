import { el } from '../lib.js';

const moduleUrl = new URL('./mail-view.js', import.meta.url);
const revision = new URL(import.meta.url).searchParams.get('v');
if (revision) moduleUrl.searchParams.set('v', revision);

export function createDeferredMailView({ onMounted, ...options }) {
  const status = el('p', { class: 'sp-muted-note', role: 'status' }, '正在打开邮箱…');
  const retry = el('button', { type: 'button', class: 'sp-btn sp-btn-tonal', hidden: true, onclick: () => start() }, '重试打开邮箱');
  const pending = el('section', { 'aria-label': '邮箱', 'data-mail-loading': '1' }, status, retry);
  let factory = null, view = null, loading = false, failures = 0, disposed = false;
  let latest = { method: 'reveal', extra: {} };

  function mount() {
    if (disposed || !factory || view || !pending.isConnected) return;
    const restoreFocus = pending.contains(document.activeElement);
    view = factory(options);
    pending.replaceWith(view.root);
    if (restoreFocus) { view.root.tabIndex = -1; view.root.focus({ preventScroll: true }); }
    const { method, extra } = latest;
    // 快捷入口本来先打开邮箱再开写信/搜索；等待期间只保留当前页面的最新明确动作。
    if (method === 'openCompose' || method === 'focusSearch') view.reveal();
    void view[method](extra);
    onMounted?.();
  }

  function start() {
    if (disposed || loading || view) return;
    loading = true;
    if (document.activeElement === retry) { pending.tabIndex = -1; pending.focus({ preventScroll: true }); }
    retry.hidden = true;
    status.textContent = '正在打开邮箱…';
    const bundled = typeof document !== 'undefined' && Boolean(document.getElementById('hk-dist-manifest'));
    const url = new URL(moduleUrl);
    if (failures) url.searchParams.set('retry', String(failures));
    (bundled ? import('./mail-view.js') : import(url.href)).then(module => {
      factory = module.createMailView;
      if (typeof factory !== 'function') throw new Error('Mail module missing');
      mount();
    }).catch(() => {
      factory = null;
      failures += 1;
      status.textContent = '邮箱没加载出来';
      retry.hidden = false;
    }).finally(() => { loading = false; });
  }

  function run(method, extra = {}) {
    if (disposed) return false;
    if (view) return view[method](extra);
    latest = { method, extra };
    if (factory) queueMicrotask(mount);
    else if (!failures) start();
    return method === 'focusSearch';
  }

  return {
    get root() { return view?.root || pending; },
    reveal: extra => run('reveal', extra),
    openTarget: extra => run('openTarget', extra),
    openCompose: seed => run('openCompose', seed),
    focusSearch: () => run('focusSearch'),
    refresh() { view?.refresh(); },
    getTalkContext() { return view?.getTalkContext(); },
    key(e) { return view?.key(e) || false; },
    hasBackLayer() { return view?.hasBackLayer() || false; },
    dismissBackLayer() { return view?.dismissBackLayer() || false; },
    dispose() { disposed = true; view?.dispose?.(); },
  };
}
