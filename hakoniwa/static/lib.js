// 各页面共用的小工具与设计系统原语。
import {
  attachFocusTrapGuard,
  captureFocusReturn,
  createImeTracker,
  ensureVisualViewportSync,
  guardDialogImeCancel,
  registerDismissableLayer,
} from './space/overlay-primitives.js';

export const $ = (id) => document.getElementById(id);

export function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'html' || k === 'innerHTML') n.innerHTML = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    if (typeof c.then === 'function') {
      const ph = document.createComment('…');
      n.append(ph);
      c.then((x) => ph.replaceWith(...[x].flat(Infinity).filter((y) => y != null && y !== false)))
        .catch((e) => ph.replaceWith(document.createTextNode(e.message || String(e))));
      continue;
    }
    n.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return n;
}

// 统一线宽（1.75px）的定制 SVG 图标，不拿 Emoji 充当图标系统
const SVG_PATHS = {
  lock: '<rect x="4.5" y="9" width="11" height="8" rx="2"/><path d="M6.8 9V6.5a3.2 3.2 0 0 1 6.4 0V9" stroke-linecap="round"/>',
  plus: '<path d="M10 4.5v11M4.5 10h11" stroke-linecap="round"/>',
  check: '<path d="M4.5 10.5l3.5 3.5 7.5-7.5" stroke-linecap="round" stroke-linejoin="round"/>',
  chevronDown: '<path d="M5.5 8l4.5 4.5L14.5 8" stroke-linecap="round" stroke-linejoin="round"/>',
  search: '<circle cx="9" cy="9" r="5.5"/><path d="M13.5 13.5L17 17" stroke-linecap="round"/>',
  sparkles: '<path d="M10 3l1.6 4.4L16 9l-4.4 1.6L10 15l-1.6-4.4L4 9l4.4-1.6L10 3z" stroke-linejoin="round"/>',
  refresh: '<path d="M16 10a6 6 0 1 1-1.8-4.3M16 4v4h-4" stroke-linecap="round" stroke-linejoin="round"/>',
  arrow: '<path d="M5 10h10M11 6l4 4-4 4" stroke-linecap="round" stroke-linejoin="round"/>',
  close: '<path d="M6 6l8 8M14 6l-8 8" stroke-linecap="round"/>',
  pencil: '<path d="M12.8 4.6l2.6 2.6M4.5 15.5l.7-3.3 8.4-8.4a1.4 1.4 0 0 1 2 0l.6.6a1.4 1.4 0 0 1 0 2l-8.4 8.4z" stroke-linecap="round" stroke-linejoin="round"/>',
  clock: '<circle cx="10" cy="10" r="6.8"/><path d="M10 6.3V10l2.6 1.6" stroke-linecap="round" stroke-linejoin="round"/>',
  download: '<path d="M10 4v8.5M6.5 9l3.5 3.5L13.5 9M4.5 15.5h11" stroke-linecap="round" stroke-linejoin="round"/>',
  alert: '<circle cx="10" cy="10" r="7"/><path d="M10 6.5v4.2" stroke-linecap="round"/><circle cx="10" cy="13.6" r="0.9" fill="currentColor" stroke="none"/>',
};

export function icon(name, cls = 'ico') {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 20 20');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.75');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', cls);
  svg.innerHTML = SVG_PATHS[name] || SVG_PATHS.lock;
  return svg;
}

export function sealChip(label = '加密') {
  return el('span', { class: 'chip sealed', title: '「箱庭」封存层 AES-GCM 加密存储' }, icon('lock'), label);
}

let toastTimer = null;
// action：{ label, run }，在提示里放一个按钮（比如「撤销」），提示多留几秒。
export function toast(msg, kind = 'ok', { action } = {}) {
  const host = $('toast-host');
  if (!host) return;
  host.className = `toast-pop ${kind}`;
  const hide = () => { try { if (typeof host.hidePopover === 'function') host.hidePopover(); else delete host.dataset.open; } catch { delete host.dataset.open; } };
  // replaceChildren 会把 null 画成「null」四个字（不带按钮的提示条末尾一直多出个 null）：先滤掉
  host.replaceChildren(...[icon(kind === 'error' ? 'alert' : 'check'), el('span', {}, msg),
    action ? el('button', { class: 'toast-act', type: 'button', onclick: () => { clearTimeout(toastTimer); hide(); action.run(); } }, action.label) : null].filter(Boolean));
  try {
    if (typeof host.showPopover === 'function') host.showPopover();
    else host.dataset.open = 'true';
  } catch {
    host.dataset.open = 'true';
  }
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    try {
      if (typeof host.hidePopover === 'function') host.hidePopover();
      else delete host.dataset.open;
    } catch {
      delete host.dataset.open;
    }
  }, action ? 5000 : 2600);
}

export function skeletonView() {
  return el('div', { class: 'view skel-wrap', 'aria-hidden': 'true' },
    el('div', { class: 'skel skel-title' }),
    el('div', { class: 'skel skel-lede' }),
    el('div', { class: 'skel skel-block' }));
}

const supportsScopedTransition = typeof Element !== 'undefined' && 'startViewTransition' in Element.prototype;

export function runScopedTransition(scopeEl, updateDOM) {
  if (!scopeEl || !supportsScopedTransition) {
    updateDOM();
    return;
  }
  const transition = scopeEl.startViewTransition(() => {
    updateDOM();
  });
  transition.ready.catch(() => {});
}

// 换掉一页的内容：空值跳过，异步节点等好了再放；跨页切换时启用 View Transitions 与无障碍焦点路由
export function render(host, ...nodes) {
  const viewEl = el('div', { class: 'view', tabindex: '-1' }, ...nodes);
  const applyUpdate = () => {
    host.replaceChildren(viewEl);
  };
  if (host.dataset.navTransition === '1' && document.startViewTransition) {
    delete host.dataset.navTransition;
    const transition = document.startViewTransition(applyUpdate);
    transition.finished.finally(() => {
      const active = document.activeElement;
      if (!active || active === document.body || !host.contains(active)) {
        viewEl.focus({ preventScroll: true });
      }
    });
  } else {
    delete host.dataset.navTransition;
    applyUpdate();
  }
}

// 部署重启那一两秒，Cloudflare 会替箱庭回 502/52x，正文是英文（「The origin web server returned an invalid…」）。
// 2026-11-15 体验审查：这句英文原样弹在日历页上，页面空着。读数据的请求（GET）悄悄重试几次；写的请求不重试，免得记两遍，
// 只把话换成人话。箱庭自己回的错误都带 error 字段，不算网关错误。
const GATEWAY_STATUS = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);
const GATEWAY_RETRY_MS = [800, 1600, 3200, 5000];
export const GATEWAY_WORDS = '箱庭正在更新，过几秒会自己好';
const sleep = (ms, signal) => new Promise((ok, fail) => {
  if (signal?.aborted) { fail(Object.assign(new Error('Aborted'), { name: 'AbortError' })); return; }
  const onAbort = () => { clearTimeout(t); fail(Object.assign(new Error('Aborted'), { name: 'AbortError' })); };
  const t = setTimeout(() => { signal?.removeEventListener('abort', onAbort); ok(); }, ms);
  signal?.addEventListener('abort', onAbort, { once: true });
});

export async function api(path, opts = {}, { gatewayRetryMs = GATEWAY_RETRY_MS } = {}) {
  const method = String(opts.method || 'GET').toUpperCase();
  const signal = opts.signal;
  const retries = method === 'GET' ? gatewayRetryMs : [];
  for (let attempt = 0; ; attempt++) {
    if (signal?.aborted) throw Object.assign(new Error('Aborted'), { name: 'AbortError' });
    let r;
    try {
      r = await fetch(path, { credentials: 'same-origin', ...opts, headers: { Accept: 'application/json', ...(opts.headers || {}) } });
    } catch (err) {
      if (err?.name === 'AbortError' || signal?.aborted) throw err;
      if (attempt < retries.length) { await sleep(retries[attempt], signal); continue; }
      const e = new Error(GATEWAY_WORDS); e.status = 0; e.gateway = true; throw e;
    }
    const j = await r.json().catch(() => ({}));
    if (r.ok) return j;
    const gateway = GATEWAY_STATUS.has(r.status) && (!j.error || j.error === 'restarting');
    if (gateway && attempt < retries.length && !signal?.aborted) { await sleep(retries[attempt], signal); continue; }
    let detailMsg = '';
    if (Array.isArray(j.detail)) {
      detailMsg = j.detail.map((item) => (typeof item === 'string' ? item : (item?.msg || item?.message || ''))).filter(Boolean).join('；');
    } else if (j.detail && typeof j.detail === 'object') {
      detailMsg = j.detail.message || j.detail.msg || j.detail.error || '';
    } else if (typeof j.detail === 'string') {
      detailMsg = j.detail;
    }
    const rawMsg = detailMsg || (typeof j.error === 'string' ? j.error : '') || `请求未成功（${r.status}）`;
    const cleanMsg = /UniqueViolation|IntegrityError|ReadOnlySQLTransaction|PostgresError|InvalidTextRepresentation|UndefinedColumn|psycopg|asyncpg|Traceback/i.test(rawMsg)
      ? '数据保存冲突或服务开小差了，请稍后再试。'
      : rawMsg;
    const e = new Error(gateway ? GATEWAY_WORDS : cleanMsg);
    e.status = r.status;
    e.code = j.error;
    e.accepted = j.accepted;
    e.uncertain = Boolean(j.uncertain_delivery);
    e.conflict = j.error === 'idempotency_conflict';
    if (gateway) e.gateway = true;
    throw e;
  }
}

// ---------- 提醒框与弹层（2026-11-09 苹果化第 2 批，取代 window.confirm / prompt；样式在 static/ui/components.css） ----------
let dialogSeq = 0;

// 提醒框：一句标题、可选一段说明、「取消」和写明结果的按钮。按 Esc 或点「取消」都算否。返回 Promise<boolean>。
// destructive 时结果按钮是红色实心，默认焦点落在「取消」上，免得回车误删。
function dismissSpaceSpeakBarIfOpen() {
  // 箱庭空间说话栏开着时先收起，别和确认框 / sheet 叠两层（ref）
  try {
    if (document.querySelector('.hk-space-root.is-chat-summoned')) {
      window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar'));
    }
  } catch { /* ignore */ }
}

export function confirmDialog(title, { detail = '', confirm = '确定', cancel = '取消', destructive = false } = {}) {
  return new Promise((resolve) => {
    dismissSpaceSpeakBarIfOpen();
    ensureVisualViewportSync();
    const restoreFocus = captureFocusReturn();
    const id = `ui-dlg-${++dialogSeq}`;
    const ok = el('button', { type: 'button', class: destructive ? 'btn danger solid' : 'btn' }, confirm);
    const no = el('button', { type: 'button', class: 'btn quiet' }, cancel);
    const dlg = el('dialog', { class: 'ui-alert', role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': id, ...(detail ? { 'aria-describedby': `${id}-d` } : {}) },
      el('div', { class: 'ui-alert-body' },
        el('h2', { class: 'ui-alert-title', id }, title),
        detail ? el('p', { class: 'ui-alert-detail', id: `${id}-d` }, detail) : null),
      el('div', { class: 'ui-alert-acts' }, no, ok));
    let answer = false;
    const imeTracker = createImeTracker(dlg);
    const unguardIme = guardDialogImeCancel(dlg, null, { imeTracker });
    const unguardFocus = attachFocusTrapGuard(dlg, { imeTracker });
    const unregisterLayer = registerDismissableLayer({ element: dlg, onDismiss: () => dlg.close(), imeTracker });
    ok.addEventListener('click', () => { answer = true; dlg.close(); });
    no.addEventListener('click', () => dlg.close());
    dlg.addEventListener('close', () => {
      unregisterLayer();
      unguardFocus();
      unguardIme();
      imeTracker.destroy();
      dlg.remove();
      restoreFocus({ closedContainer: dlg, postCloseGuard: true });
      resolve(answer);
    });
    document.body.append(dlg);
    dlg.showModal();
    (destructive ? no : ok).focus();
  });
}

// 弹层：桌面居中，手机从底部弹起（带抓手，往下拖可关）。一次只开一个：再开会先关掉上一个。
export function sheet(title, body, { actions = [], onClose } = {}) {
  dismissSpaceSpeakBarIfOpen();
  ensureVisualViewportSync();
  const prevSheet = document.querySelector('dialog.ui-sheet[open]');
  const savedBeforeClose = prevSheet?._hkRestoreFocus?.savedElement;
  if (prevSheet) prevSheet.close();
  const restoreFocus = captureFocusReturn({ savedEl: savedBeforeClose });
  const id = `ui-dlg-${++dialogSeq}`;
  const grabber = el('div', { class: 'ui-sheet-grabber', 'aria-hidden': 'true' });
  const dlg = el('dialog', { class: 'ui-sheet', 'aria-labelledby': id },
    grabber,
    el('div', { class: 'ui-sheet-head' },
      el('h2', { class: 'ui-sheet-title', id }, title),
      el('button', { type: 'button', class: 'ui-sheet-close', 'aria-label': '关闭', onclick: () => dlg.close() }, icon('close'))),
    el('div', { class: 'ui-sheet-body' }, body),
    actions.length ? el('div', { class: 'ui-sheet-acts' }, actions) : null);
  dlg._hkRestoreFocus = restoreFocus;
  const imeTracker = createImeTracker(dlg);
  const unguardIme = guardDialogImeCancel(dlg, null, { imeTracker });
  const unguardFocus = attachFocusTrapGuard(dlg, { imeTracker });
  const unregisterLayer = registerDismissableLayer({ element: dlg, onDismiss: () => dlg.close(), imeTracker });
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });   // 点遮罩关
  let startY = null;
  grabber.addEventListener('pointerdown', (e) => { startY = e.clientY; grabber.setPointerCapture(e.pointerId); });
  grabber.addEventListener('pointermove', (e) => { if (startY != null) dlg.style.translate = `0 ${Math.max(0, e.clientY - startY)}px`; });
  grabber.addEventListener('pointerup', (e) => {
    const dy = startY == null ? 0 : e.clientY - startY;
    startY = null;
    dlg.style.translate = '';
    if (dy > 90) dlg.close();
  });
  dlg.addEventListener('close', () => {
    unregisterLayer();
    unguardFocus();
    unguardIme();
    imeTracker.destroy();
    dlg.remove();
    restoreFocus({ closedContainer: dlg, postCloseGuard: true });
    if (onClose) onClose();
  });
  document.body.append(dlg);
  dlg.showModal();
  return { dialog: dlg, close: () => dlg.close() };
}

// 采纳「生成邀请码」卡片后，码只在这一次回应里：用弹层显示，能复制，倒计时，不存、不再出现（2026-11-09）
export const showInviteCode = (r) => {
  if (!r || !r.invite_code) return;
  const until = Date.now() + (r.invite_minutes || 10) * 60e3;
  const left = el('p', { class: 'ui-note num' });
  const tick = () => {
    const s = Math.max(0, Math.round((until - Date.now()) / 1000));
    left.textContent = s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} 后失效` : '已经失效，需要的话请管家再生成一个';
    left.classList.toggle('warn', !s);
    return s;
  };
  tick();
  const timer = setInterval(() => { if (!tick()) clearInterval(timer); }, 1000);
  const code = el('p', { class: 'ui-code' }, r.invite_code);
  const copy = el('button', { type: 'button', class: 'btn' }, '复制邀请码');
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(r.invite_code);
      copy.textContent = '已复制';
    } catch {
      getSelection()?.selectAllChildren(code);
      copy.textContent = '已选中，按 ⌘C 复制';
    }
  });
  sheet('新设备的邀请码', [
    code,
    left,
    el('p', { class: 'ui-note' }, `在新设备打开 ${location.host}，把它粘贴到登录页的「邀请码」一栏，填个设备名再登记。只显示这一次，用一次就失效。`),
  ], { actions: [copy], onClose: () => clearInterval(timer) });
  copy.focus();
};

export const post = (path, body) => api(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

export const day = (iso) => (iso ? String(iso).slice(0, 10) : '');
export const clock = (iso) => (iso ? new Date(iso).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) : '');
export const ago = (n) => (n == null ? '未记录' : n <= 0 ? '今天' : n === 1 ? '昨天' : n < 31 ? `${n} 天前` : n < 365 ? `${Math.round(n / 30)} 个月前` : `${Math.round(n / 365)} 年前`);
export const left = (n) => (n == null ? '' : n < 0 ? `已过期 ${-n} 天` : n === 0 ? '今天到期' : `${n} 天后`);
export const since = (todayIso, iso) => Math.round((new Date(todayIso) - new Date(day(iso))) / 864e5);
export const isLocal = (v) => /^(https?:\/\/)?(127\.|localhost|0\.0\.0\.0|10\.|192\.168\.|\[?::1)/i.test(v || '');
export const href = (v) => (/^https?:\/\//i.test(v) ? v : 'https://' + v);

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
export function formatDateHeader(iso) {
  if (!iso) return '';
  const d = new Date(`${String(iso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getMonth() + 1}月${d.getDate()}日 · ${WEEKDAYS[d.getDay()]}`;
}

// 仅剥离明确的内部系统前缀（如 对应年轮 ref、hk_pulse:），不误删正常文本中的 #1/#42 等编号
export function humanizeText(s) {
  if (!s) return '';
  return String(s)
    .replace(/[（(]\s*对应年轮(?:待办)?\s*#\d+(?:\s*[/、,，和与]\s*#\d+)*\s*[）)]/g, '')
    .replace(/(?:年轮(?:待办)?|事实|记录|条目)\s*#\d+(?:\s*[/、,，]\s*#\d+)*/g, '')
    .replace(/(?:hk_pulse|hk_trajectory|alife_pulse|alife_trajectory|nenrin_recent|hk_digest)\s*(?:[：:]?\s*标为\s*(?:high|medium|low))?\s*[：:]\s*/gi, '')
    .replace(/张力等级\s*(?:high|medium|low)[；;，,\s]*/gi, '')
    .replace(/^20\d{2}-\d{2}-\d{2}\s+(?:(?:待店主决定|仍待店主决定|待店主|待用户|待\s*[A-Za-z][\w-]{0,15}\s*决定)[：:]\s*)?/, '')
    .replace(/^(?:待店主决定|仍待店主决定|待店主|待用户|待你|待\s*[A-Za-z][\w-]{0,15}\s*决定|待\s*agent|待\s*Agent)\s*[：:]\s*/, '')
    .replace(/[；;，,]\s*[；;，,]+/g, '，')
    .replace(/^[；;，,：:\s]+/, '');
}

export function cleanPreview(s) {
  if (!s) return '';
  return humanizeText(s)
    .replace(/\s+/g, ' ')
    .trim();
}

export function tile(k, v, c, hot, linkHref) {
  const tag = linkHref ? 'a' : 'div';
  const attrs = { class: 'tile' + (hot ? ' hot' : '') + (linkHref ? ' interactive' : '') };
  if (linkHref) attrs.href = linkHref;
  return el(tag, attrs,
    el('div', { class: 'k' }, k),
    el('div', { class: 'v num' }, v),
    c ? el('div', { class: 'c' }, c) : null);
}

export function longText(text) {
  const cleaned = humanizeText(text);
  const p = el('p', { class: 'text' }, cleaned);
  if (!cleaned || cleaned.length <= 160) return [p];
  p.classList.add('clamp');
  const b = el('button', { class: 'linkish expand-btn', type: 'button', onclick: () => { const open = p.classList.toggle('clamp'); b.textContent = open ? '展开全文' : '收起'; } }, '展开全文');
  return [p, b];
}

export function nextItem(todayIso, n, withProject) {
  return [...longText(n.text), el('p', { class: 'meta' },
    withProject ? el('a', { class: 'pill link-pill', href: `#/projects/${encodeURIComponent(n.project)}` }, n.project) : null,
    el('span', {}, ago(since(todayIso, n.evidence_date))))];
}

export function section(title, count, ...rest) {
  return el('h2', { class: 'sec-head' },
    el('span', { class: 'sec-title' }, title),
    count != null ? el('span', { class: 'count num' }, count) : null,
    ...rest);
}

// 顶部轻量化分段视图切换器（让多模块页面一次只呈现一个清爽视图，告别无限向下滚动）
export function subTabs(tabs, storageKey = null) {
  const valid = tabs.filter(Boolean);
  let activeKey = valid[0]?.key;
  let fromUrl = false;
  // 地址里的 ?tab= 优先（日历「去重新连接」链到 #/settings?tab=mail；截图流水线也靠这个落到邮箱段）
  try {
    const tabFromUrl = new URLSearchParams((location.hash.split('?')[1]) || '').get('tab');
    if (tabFromUrl && valid.some((t) => t.key === tabFromUrl)) {
      activeKey = tabFromUrl;
      fromUrl = true;
    }
  } catch { /* ignore */ }
  if (!fromUrl && storageKey) {
    try {
      const saved = sessionStorage.getItem(`hk-tab-${storageKey}`);
      if (saved && valid.some((t) => t.key === saved)) activeKey = saved;
    } catch { /* ignore */ }
  }
  const bar = el('div', { class: 'subtabs', role: 'tablist' });
  const panels = new Map();
  const btns = new Map();

  const activate = (key) => {
    activeKey = key;
    if (storageKey) {
      try { sessionStorage.setItem(`hk-tab-${storageKey}`, key); } catch { /* ignore */ }
    }
    for (const [k, b] of btns.entries()) {
      const on = k === key;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', String(on));
    }
    for (const [k, p] of panels.entries()) {
      p.hidden = k !== key;
    }
    btns.get(key)?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });   // 窄屏横向滑动时选中的那段要露出来
  };

  for (const t of valid) {
    const btn = el('button', {
      type: 'button',
      role: 'tab',
      class: t.key === activeKey ? 'on' : null,
      'aria-selected': String(t.key === activeKey),
      onclick: () => activate(t.key),
    }, t.label, t.count != null ? el('span', { class: 'tab-count num' }, t.count) : null);
    btns.set(t.key, btn);
    bar.append(btn);
    const panel = el('div', { class: 'subtab-panel', hidden: t.key !== activeKey }, ...(Array.isArray(t.content) ? t.content : [t.content]));
    panels.set(t.key, panel);
  }

  return [bar, ...panels.values()];
}

export function canDraftMailReply(g) {
  if (!g || typeof g !== 'object') return false;
  if (g.can_agent_act === false) return false;
  if (g.can_draft_reply === false) return false;
  const ak0 = String(g.action_kind || '').trim().toLowerCase();
  if (ak0 === 'human_only') return false;
  if (g.can_agent_act !== true && !['draft_reply', 'reply_draft', 'agent_draft', 'agent'].includes(ak0)) return false;
  const fromStr = String(g.from || g.sender || '').toLowerCase();
  const domStr = String(g.domain || '').toLowerCase();
  if (domStr === 'github.com') return false;
  if (/(^|[<@\s.-])(no-?reply|donotreply|do-not-reply|notifications|mailer-daemon|postmaster|automated)([@>+\s.-]|$)/i.test(fromStr)) return false;
  const ak = String(g.action_kind || '').trim().toLowerCase();
  if (ak) return ['draft_reply', 'reply_draft', 'agent_draft'].includes(ak);
  return g.can_agent_act === true;
}

// 探测结果涂到页面上的圆点。点上 data-ep 是登记的原文。
export function paintDots(root, results) {
  for (const d of root.querySelectorAll('.dot[data-ep]')) {
    if (!d.dataset.ep) continue;
    const r = results[d.dataset.ep];
    d.classList.remove('wait', 'up', 'down', 'skip', 'none');
    if (!r) { d.classList.add('none'); d.title = '没探测'; continue; }
    d.classList.add(r.state);
    d.title = r.state === 'up' ? `在线，HTTP ${r.status}${r.detail ? '，' + r.detail : ''}，${r.ms} ms`
      : r.state === 'down' ? `连不上：${r.detail || ''}${r.status ? ' HTTP ' + r.status : ''}` : r.detail || '';
  }
}
