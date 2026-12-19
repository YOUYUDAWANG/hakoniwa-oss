// 「箱庭」网页：以光学新空间（#/space）为唯一主界面，旧 #/os 与经典页已于 2026-11-19 彻底下线并自动映射至新空间对应姿态。
import { el, $, skeletonView } from './lib.js';
import spaceView from './space/space-shell.js';
import { primeSpaceBootstrap } from './space/space-api.js';
import { keepSpaceMounted } from './space/space-stay.js';
import loginView from './views/login.js';

const LEGACY_TO_SPACE = {
  os: '#/space',
  today: '#/space',
  chat: '#/space/talk',
  projects: '#/space/projects',
  resources: '#/space/fleet',
  inventory: '#/space/fleet',
  finance: '#/space/economy',
  health: '#/space/review?tab=rhythm',
  reviews: '#/space/review?tab=briefs',
  mail: '#/space',
  books: '#/space',
  cinema: '#/space',
  music: '#/space',
  gallery: '#/space',
  life: '#/space/review',
  trajectory: '#/space/review',
  goals: '#/space/projects',
  people: '#/space',
  search: '#/space',
  settings: '#/space/settings',
  more: '#/space',
  heart: '#/space/growth',
  understand: '#/space/growth',
};

let shownAt = 0;
let routeSeq = 0;   // 快速切页时慢请求后到的不能覆盖新页

// 主题切换（自动 / 浅色 / 深色）并响应系统外观变化
const THEME_NAMES = { auto: '自动', light: '浅色', dark: '深色' };
const THEME_ORDER = ['auto', 'light', 'dark'];
const darkMql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
const narrowMql = window.matchMedia ? window.matchMedia('(max-width: 743px)') : null;

export function applyTheme(mode) {
  const clean = THEME_ORDER.includes(mode) ? mode : 'auto';
  const schemeMeta = document.querySelector('meta[name="color-scheme"]');
  if (clean === 'auto') {
    delete document.documentElement.dataset.theme;
    if (schemeMeta) schemeMeta.content = 'light dark';
  } else {
    document.documentElement.dataset.theme = clean;
    if (schemeMeta) schemeMeta.content = clean;
  }
  const lbl = $('theme-label');
  if (lbl) lbl.textContent = THEME_NAMES[clean];
  window.dispatchEvent(new Event('hk-theme-change'));
}

function initTheme() {
  // 新空间由 space-appearance.js 作为唯一主题真源，避免首屏或系统深浅切换时冲掉暖纸/画境标记
  const spaceOwned = () => Boolean(document.documentElement.dataset.spaceAppearance)
    || !location.hash || location.hash === '#/' || location.hash.startsWith('#/space');
  if (!spaceOwned()) {
    let saved = 'auto';
    try { saved = localStorage.getItem('hk-theme') || 'auto'; } catch { /* 隐私模式 */ }
    applyTheme(saved);
  }
  const cycle = () => {
    let cur = 'auto';
    try { cur = localStorage.getItem('hk-theme') || 'auto'; } catch { /* ignore */ }
    const next = THEME_ORDER[(THEME_ORDER.indexOf(cur) + 1) % THEME_ORDER.length];
    try { localStorage.setItem('hk-theme', next); } catch { /* ignore */ }
    applyTheme(next);
  };
  $('theme-btn')?.addEventListener('click', cycle);
  $('theme-btn-mob')?.addEventListener('click', cycle);
  if (darkMql?.addEventListener) {
    darkMql.addEventListener('change', () => {
      if (spaceOwned()) return;
      let cur = 'auto';
      try { cur = localStorage.getItem('hk-theme') || 'auto'; } catch { /* ignore */ }
      if (cur === 'auto') applyTheme('auto');
    });
  }
}
initTheme();

// 全局快捷键：⌘K / Ctrl+K 或非输入态下按 / 直达全局搜索。
// 新空间自己接管这两下（⌘K 叫出对话，/ 开底册），这里不能把地址改去搜索页。
window.addEventListener('keydown', (e) => {
  if (document.body.classList.contains('is-space-mode')) return;
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    location.hash = '#/search';
    setTimeout(() => document.querySelector('#page input[type="search"]')?.focus(), 60);
    return;
  }
  if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey) {
    const tag = document.activeElement?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || document.activeElement?.isContentEditable) return;
    e.preventDefault();
    location.hash = '#/search';
    setTimeout(() => document.querySelector('#page input[type="search"]')?.focus(), 60);
  }
});

async function route(ev) {
  shownAt = Date.now();
  const host = $('page');
  // 人已经在新空间里、地址仍是 #/space：不要拆掉重画。重画会在地址没写姿态时掉回当下台面。
  if (ev && ev.type === 'hashchange' && keepSpaceMounted(location.hash, {
    inSpace: document.body.classList.contains('is-space-mode'),
    hasRoot: Boolean(host?.querySelector?.('.hk-space-root')),
  })) {
    return;
  }
  const seq = ++routeSeq;
  if (typeof host._dispose === 'function') {   // 上一页挂的监听器、EventSource 等，切页前清掉
    try { host._dispose(); } catch { /* ignore */ }
    host._dispose = null;
  }
  let auth = null;
  const isFixture = /[?&]fixture=1(?:&|$)/.test(location.search || '') || /[?&]fixture=1(?:&|$)/.test(location.hash || '');
  try {
    if (!isFixture) {
      const bootRes = await fetch('/api/space/bootstrap', { credentials: 'same-origin' });
      if (bootRes.ok) {
        const boot = await bootRes.json();
        if (boot && boot.auth && !boot.auth.unavailable) {
          auth = boot.auth;
          primeSpaceBootstrap(boot);
        }
      }
    }
    if (!auth) {
      auth = await fetch('/api/auth/state', { credentials: 'same-origin' }).then((r) => r.json());
    }
  } catch {
    host.replaceChildren(el('p', { class: 'error' }, '连不上箱庭（Hakoniwa），等一下再刷新。'));
    return;
  }
  const loggedIn = Boolean(auth.logged_in);
  $('tabs').hidden = !loggedIn;
  if ($('quick-search')) $('quick-search').hidden = !loggedIn;
  if ($('mob-search')) $('mob-search').hidden = !loggedIn;
  if ($('who')) $('who').textContent = loggedIn ? auth.device : '';
  document.body.classList.toggle('is-auth', loggedIn);
  if (seq !== routeSeq) return;
  if (!loggedIn) { loginView(host, auth, route); return; }

  const rawHash = location.hash || '';
  const [rawPath, rawQuery = ''] = rawHash.split('?');
  const explicitRoute = (rawPath.match(/^#\/?(\w+)/) || [])[1] || '';
  if (explicitRoute && explicitRoute !== 'space') {
    const baseTarget = LEGACY_TO_SPACE[explicitRoute] || '#/space';
    let targetHash = baseTarget;
    if (rawQuery) {
      const [tPath, tQuery = ''] = baseTarget.split('?');
      const merged = new URLSearchParams(tQuery);
      for (const [k, v] of new URLSearchParams(rawQuery)) merged.set(k, v);
      targetHash = `${tPath}?${merged.toString()}`;
    }
    try { history.replaceState(null, '', targetHash); } catch { location.hash = targetHash; }
  }
  const name = 'space';
  const page = spaceView;
  document.body.classList.remove('is-chat-page', 'is-os-mode');
  document.body.classList.add('is-space-mode');
  document.documentElement.dataset.form = 'space';
  const MORE_MOB = ['trajectory', 'projects', 'mail', 'finance', 'resources', 'health', 'search', 'settings', 'reviews', 'people', 'life', 'understand', 'heart', 'more'];
  for (const a of document.querySelectorAll('#top a[data-page]')) {
    const isNarrowLink = a.classList.contains('narrow-only');
    const match = a.dataset.page === name || (isNarrowLink && a.dataset.page === 'more' && MORE_MOB.includes(name));
    if (match) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  host.setAttribute('aria-busy', 'true');
  const isRouteSwitch = Boolean(host.firstElementChild && host.dataset.page && host.dataset.page !== name);
  if (!host.firstElementChild) {
    host.replaceChildren(skeletonView());
  } else if (isRouteSwitch) {
    host.dataset.navTransition = '1';
  }
  host.dataset.page = name;
  try {
    await page(host);
  } catch (e) {
    if (seq !== routeSeq) return;
    if (e.status === 401) {
      loginView(host, { ...auth, logged_in: false }, route);
      return;
    }
    host.replaceChildren(el('div', { class: 'view' }, el('p', { class: 'error' }, e.message || String(e))));
  } finally {
    host.removeAttribute('aria-busy');
  }
  if (seq !== routeSeq) return;
  window.scrollTo(0, 0);
  focusRecord(host);
}

// 地址带 ?focus=集合:编号 时（搜索结果点进来），滚到那一条并闪一下；它在收起的区域里就展开
// （2026-11-09 vision「查找旧经历：能回到来源」：原来只有人能定位到具体那个，流水、经历、体检等只跳到页面顶上）
function focusKeyOf() {
  return new URLSearchParams(location.hash.split('?')[1] || '').get('focus');
}

function focusRecord(hostOrFn, tries = 20, key = focusKeyOf()) {
  if (!key) return;
  const host = typeof hostOrFn === 'function' ? hostOrFn() : hostOrFn;
  const mark = host?.querySelector(`[data-rec="${CSS.escape(key)}"]`);
  const row = mark?.closest('li, article, .ledger-row, .tl-item, .ui-row') || mark;
  if (!row) {   // 切页动画、桌面窗口里内容是异步放进去的，等一会儿再找（最多 2 秒）
    if (tries > 0) setTimeout(() => focusRecord(hostOrFn, tries - 1, key), 100);
    return;
  }
  for (let d = row.closest('details:not([open])'); d; d = d.parentElement?.closest('details:not([open])')) d.open = true;
  row.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  row.classList.add('is-focus-rec');
  setTimeout(() => row.classList.remove('is-focus-rec'), 2400);
}

window.addEventListener('hashchange', route);
narrowMql?.addEventListener?.('change', () => {
  if (!document.body.classList.contains('is-space-mode')) route();
});   // 窗口在手机宽度和桌面宽度之间切换时换布局（四态空间靠响应式 CSS 自适应，不卸载整壳）

// 离开 5 秒以上再切回窗口或标签页，自动重新拉取最新状态（比如刚跟 Grok Bot / 爱丽丝聊完）；正在输入时不打断
function refreshIfIdle() {
  if (document.visibilityState !== 'visible' || Date.now() - shownAt < 5e3) return;
  if (document.body.classList.contains('is-space-mode')) {   // 四态空间：不整页重画（SSE、播放态都留着），只发轻量刷新信号
    shownAt = Date.now();
    window.dispatchEvent(new Event('hk-os-refresh'));
    return;
  }
  const typing = [...document.querySelectorAll('#page textarea, #page input[type=text], #page input[type=search]')].some((x) => x.value.trim());
  if (!typing && !document.querySelector('.chat-msg.is-streaming')) route();
}
document.addEventListener('visibilitychange', refreshIfIdle);
window.addEventListener('focus', refreshIfIdle);
route();
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').then((reg) => reg.update()).catch(() => {});
