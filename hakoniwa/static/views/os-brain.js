// ★ 箱庭 · Hakoniwa 共享大脑与器物原语层 (os-brain.js)
// - createHub()：按需拉真实接口、缓存、订阅；拿不到就记下错误，不脑补数据。
// - createBridge()：把意图交给聊天内核（chat-core），走 POST /api/butler/run + SSE；在 Focus 二级工作台下自动联动右下角管家手账卷轴。
// - osDrawer()：28px 竖排档案夹书脊 + 凸起分类索引耳（Folder Tab），主列表不消失，随时点书脊或 Esc 秒回原位。
// - delegateBtn / nijikaBtn：模切委托贴纸按钮，点击触发揭起残影 + 二次贝塞尔抛物线 FLIP 飞向管家。
import { el, api, cleanPreview } from '../lib.js';
import { skin } from './os-skin.js';
import { flyStickerToTarget } from './os-motion.js';

export const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

const SOURCES = {
  today: '/api/today',
  butler: '/api/butler',
  goals: '/api/digest/goals',
  goalsAll: '/api/c/goals?limit=200',
  projects: '/api/projects',
  trajectory: '/api/trajectory',
  events: '/api/c/life_events?limit=200',
  journal: '/api/c/journal?limit=100',
  conclusions: '/api/c/conclusions?limit=100',
  outbox: '/api/mailbox/outbox',
  mailTodo: '/api/mail/todo',
  mailInfo: '/api/mail/info',
  mailbox: '/api/mailbox',
  people: '/api/digest/people',
  finance: '/api/digest/finance',
  subs: '/api/subscriptions',
  devices: '/api/digest/devices',
  inventory: '/api/inventory',
  health: '/api/digest/health',
  pulse: '/api/pulse',
  daylog: '/api/connectors/day-log',
  live: '/api/live',
  quotas: '/api/quotas',
};

export function createHub() {
  const data = new Map();      // key -> json
  const errors = new Map();    // key -> message
  const inflight = new Map();  // key -> promise
  const subs = new Set();      // { keys:Set, fn }
  const notify = (keys) => {
    for (const s of subs) if (!s.keys || keys.some((k) => s.keys.has(k))) { try { s.fn(keys); } catch (e) { console.error(e); } }
  };
  const load = (key, { force = false } = {}) => {
    if (!SOURCES[key]) return Promise.resolve(null);
    if (!force && data.has(key)) return Promise.resolve(data.get(key));
    if (inflight.has(key)) return inflight.get(key);
    const p = api(SOURCES[key]).then((j) => { data.set(key, j); errors.delete(key); return j; })
      .catch((e) => { errors.set(key, e.message || String(e)); if (!data.has(key)) data.set(key, null); return data.get(key); })
      .finally(() => { inflight.delete(key); });
    inflight.set(key, p);
    return p;
  };
  return {
    get: (key) => data.get(key) ?? null,
    error: (key) => errors.get(key) || '',
    loaded: (key) => data.has(key),
    load,
    async need(keys) { await Promise.all(keys.map((k) => load(k))); return keys.map((k) => data.get(k)); },
    async refresh(keys) {
      const list = (keys || [...data.keys()]).filter((k) => SOURCES[k]);
      await Promise.all(list.map((k) => load(k, { force: true })));
      notify(list);
    },
    on(keys, fn) { const s = { keys: keys ? new Set(keys) : null, fn }; subs.add(s); return () => subs.delete(s); },
    loadedKeys: () => [...data.keys()],
  };
}

// 聊天内核由主舞台注册进来；支持 Lobby 左翼无框茶叙流 + Focus 右下角破框管家局部手账卷轴
export function createBridge({ wm, hub, onFocusCompanionRun = null }) {
  let core = null;
  let companionHook = onFocusCompanionRun;
  const queue = [];

  const focusChat = () => {
    // 若当前处于 Focus 二级大工作台且挂载了右下角破框管家卷轴，直接唤起右下角局部卷轴，不打断当前工作台！
    const osRoot = document.querySelector('.nijika-os-root');
    const stageMode = osRoot?.dataset?.stageMode || 'lobby';
    if (stageMode === 'focus' && companionHook) {
      companionHook({ openScroll: true });
      return;
    }
    if (stageMode === 'lobby' && wm && !wm.openSet.has('chat')) {
      // 干净桌面（2026-11-09）后大厅默认不开对话窗口：要先开出来，不然点 Dock 的对话图标什么都不发生
      wm.open('chat');
      wm.focus?.('chat');
      return;
    }
    if (stageMode === 'lobby') {
      const lobbyChat = document.querySelector('.os-lobby-wing-left, .os-tea');
      if (lobbyChat) {
        lobbyChat.classList.remove('is-attn');
        void lobbyChat.offsetWidth;
        lobbyChat.classList.add('is-attn');
        setTimeout(() => lobbyChat.classList.remove('is-attn'), 900);
      }
      return;
    }
    if (wm) {
      wm.open('chat');
      wm.focus('chat');
      const rec = wm.windows.get('chat');
      if (rec?.node) {
        rec.node.classList.add('is-attn');
        setTimeout(() => rec.node.classList.remove('is-attn'), 900);
      }
    }
  };

  const after = async (r) => r;
  const guard = (fn) => {
    if (!core) return new Promise((ok) => queue.push(() => ok(fn())));
    if (core.isRunning()) {
      focusChat();
      window.dispatchEvent(new CustomEvent('nijika-os-toast', { detail: skin.line('busy.again') }));
      return Promise.resolve(null);
    }
    return fn();
  };

  return {
    attach(c) { core = c; while (queue.length) queue.shift()(); },
    setCompanionHook(fn) { companionHook = fn; },
    core: () => core,
    focusChat,
    runIntent(intent, { display = '', refresh = [] } = {}) {
      return guard(async () => {
        focusChat();
        skin.setCompanionState('thinking', { bubble: display ? `收到：「${display}」` : null });
        return after(await core.runIntent(intent, { display }), refresh);
      });
    },
    ask(text, { job = 'ask', depth = null, refresh = [] } = {}) {
      const t = String(text || '').trim();
      if (!t && !['mentor', 'organize', 'backfill'].includes(job)) return Promise.resolve(null);
      return guard(async () => {
        focusChat();
        skin.setCompanionState('thinking');
        return after(await core.runText(t, { job, depth }), refresh);
      });
    },
    runJob(text, { job = 'ask', display = '', depth = null, refresh = [] } = {}) {
      return guard(async () => {
        focusChat();
        skin.setCompanionState('thinking');
        return after(await core.runText(text, { job, display, depth }), refresh);
      });
    },
    reply(target, prefill = '') { focusChat(); if (core) core.setReplyTarget(target, prefill); },
  };
}

// ---------- 档案夹抽屉（原生全幅详情页，支持 Esc 与返回按钮秒回列表） ----------
export function osDrawer(root, main, { onClose = null, spineLabel = '返回列表' } = {}) {
  root.classList.add('os-drawer-host');
  const spineBtn = el('button', {
    type: 'button',
    class: 'os-folder-spine',
    hidden: true,
    title: '点击返回或按 Esc 收起档案夹',
  },
  el('span', { class: 'os-spine-text' }, spineLabel));

  const panel = el('section', { class: 'os-drawer', hidden: true, role: 'dialog', 'aria-modal': 'false' });
  root.append(spineBtn, panel);

  let scrollY = 0;
  let open = false;
  let lastTriggerEl = null;
  let currentFullWidth = false;
  // 苹果式列表 + 详情（2026-11-09）：窗口够宽时列表留在左边、详情在右边，点哪条哪条高亮；窄了才整页换成详情
  const SPLIT_MIN = 760;
  const isSplit = () => root.clientWidth >= SPLIT_MIN;
  let selectedEl = null;
  main.addEventListener('click', (e) => {
    const row = e.target.closest('article, li, [role="button"], .os-studio-card, .os-item-card, .os-person-row, .os-film-card, button');
    if (row && main.contains(row)) lastRowClicked = row;
  }, true);
  let lastRowClicked = null;
  const markSelected = (on) => {
    if (selectedEl) selectedEl.classList.remove('is-selected');
    selectedEl = on && lastRowClicked && lastRowClicked.isConnected ? lastRowClicked : null;
    if (selectedEl) selectedEl.classList.add('is-selected');
  };
  if (typeof ResizeObserver === 'function') {
    new ResizeObserver(() => {
      const split = !currentFullWidth && isSplit();
      root.classList.toggle('is-split', open && split);
      main.hidden = open && !split;
    }).observe(root);
  }
  const scroller = () => root.closest('.os-win-body, .os-focus-workbench-body') || root;

  const onKey = (e) => {
    if (open && e.key === 'Escape') {
      e.stopPropagation();
      e.preventDefault();
      close();
    }
  };

  const close = () => {
    if (!open) return;
    open = false;
    window.removeEventListener('keydown', onKey);
    root.removeEventListener('keydown', onKey);
    skin.sfx('page.flip', 0.34);
    root.classList.remove('is-drawer-open', 'is-split');
    markSelected(false);
    panel.hidden = true;
    spineBtn.hidden = true;
    panel.replaceChildren();
    main.hidden = false;
    requestAnimationFrame(() => {
      scroller().scrollTop = scrollY;
      if (lastTriggerEl && lastTriggerEl.isConnected && typeof lastTriggerEl.focus === 'function') {
        try { lastTriggerEl.focus({ preventScroll: true }); } catch { /* ignore */ }
      }
    });
    if (onClose) onClose();
  };

  spineBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    close();
  });

  const show = (title, body, { actions = [], back = '返回', kicker = '', fullWidth = false } = {}) => {
    if (!open) {
      scrollY = scroller().scrollTop;
      lastTriggerEl = document.activeElement;
      window.addEventListener('keydown', onKey);
      root.addEventListener('keydown', onKey);
    }
    open = true;
    currentFullWidth = Boolean(fullWidth);
    skin.sfx('page.flip', 0.38);
    const backLabel = back ? (back.startsWith('返回') ? back : `返回${back}`) : (spineLabel || '返回');
    const backText = backLabel.startsWith('‹') ? backLabel : `‹ ${backLabel}`;
    spineBtn.querySelector('.os-spine-text').textContent = backLabel;
    const split = !currentFullWidth && isSplit();
    panel.classList.toggle('is-editorial-full', currentFullWidth);
    // 分栏时列表还在左边，详情只需右上角一个 ✕（像 macOS 检查器）；窄窗口整页换成详情，左上角「‹ 返回」
    // （2026-11-09：分栏时标题前面一个「关闭」文字按钮，还抢走焦点、带一圈描边）
    const backBtn = el('button', {
      type: 'button',
      class: split ? 'os-drawer-close' : 'os-drawer-back',
      onclick: (e) => { e.stopPropagation(); close(); },
      title: split ? '关闭详情（Esc）' : '返回列表（Esc）',
      'aria-label': split ? '关闭详情' : '返回列表',
    }, split ? '✕' : backText);
    const titleEl = el('strong', { tabindex: '-1' }, title);
    panel.replaceChildren(
      el('header', { class: 'os-drawer-head' },
        split ? null : backBtn,
        el('div', { class: 'os-drawer-title' }, kicker ? el('small', {}, kicker) : null, titleEl),
        el('div', { class: 'os-drawer-acts' }, ...actions, split ? backBtn : null)),
      el('div', { class: 'os-drawer-body' }, body));
    root.classList.add('is-drawer-open');
    if (currentFullWidth) {
      root.classList.remove('is-split');
      main.hidden = true;
    } else {
      root.classList.toggle('is-split', split);
      main.hidden = !split;
    }
    markSelected(split);
    spineBtn.hidden = true;
    panel.hidden = false;
    panel.classList.remove('is-in');
    void panel.offsetWidth;
    panel.classList.add('is-in');
    requestAnimationFrame(() => {
      if (!split) scroller().scrollTop = 0;
      try { (split ? titleEl : backBtn).focus({ preventScroll: true }); } catch { /* ignore */ }
    });
  };
  panel.addEventListener('keydown', onKey);
  return { show, close, isOpen: () => open, panel };
}

// ---------- 小部件 ----------
export function pill(text, cls = '') { return el('span', { class: ('os-soft-pill ' + cls).trim() }, text); }

// 异步按钮：点了禁用、显示进行中，失败给出原因（不吞错）
export function act(label, fn, { cls = 'os-ghost-pill', busy = '…', title = null, primary = false } = {}) {
  const b = el('button', { type: 'button', class: cls + (primary ? ' is-primary' : ''), title });
  b.textContent = label;
  b.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (b.disabled) return;
    b.disabled = true;
    const prev = b.textContent;
    if (busy) b.textContent = busy === '…' ? `${prev}…` : busy;
    try { await fn(b, e); } catch (err) { toastOS(err.message || String(err), true); } finally { if (b.isConnected) { b.disabled = false; b.textContent = prev; } }
  });
  return b;
}

// 模切委托贴纸按钮（全界面唯一采用厚白边+微翘角贴纸材质的按钮，点击触发抛物线飞入管家）
export function delegateBtn(label, fn, title = null) {
  const b = el('button', {
    type: 'button',
    class: 'os-ghost-pill os-nijika-btn os-diecut-sticker-btn',
    'data-obj': 'delegate-sticker',
    title: title || skin.line('delegate.title'),
  },
  el('span', { class: 'os-nj-spark', 'aria-hidden': 'true' }, '✦'),
  el('span', { class: 'os-nj-label' }, label),
  el('span', { class: 'os-sticker-curl', 'aria-hidden': 'true' }));
  b.addEventListener('click', (e) => {
    e.stopPropagation();
    const target = document.querySelector('.os-focus-companion-bust:not([hidden]), .os-lobby-input-pod, .owui-composer-pod');
    flyStickerToTarget(b, target, `✦ ${label}`);
    fn();
  });
  return b;
}

// 兼容旧名称 nijikaBtn
export const nijikaBtn = delegateBtn;

export function toastOS(msg, isErr = false) {
  window.dispatchEvent(new CustomEvent('nijika-os-toast', { detail: isErr ? `⚠ ${msg}` : msg }));
}

export const when = (n) => (n == null ? '' : n < 0 ? `已过 ${-n} 天` : n === 0 ? '今天' : n === 1 ? '明天' : `${n} 天后`);
export const md = (iso) => { const s = String(iso || ''); return s.length >= 10 ? `${Number(s.slice(5, 7))}月${Number(s.slice(8, 10))}日` : s; };
export const fmtMoney = (v, c) => (v == null ? '—' : `${c === 'JPY' || !c ? '¥' : ''}${c === 'JPY' || !c ? Math.round(v).toLocaleString() : Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}${c && c !== 'JPY' ? ` ${c}` : ''}`);
export const fmtBag = (bag, empty = '—') => { const e = Object.entries(bag || {}).filter(([, v]) => v != null); return e.length ? e.map(([c, v]) => fmtMoney(v, c)).join(' + ') : empty; };
export const short = (s, n = 40) => { const t = cleanPreview(s); return t.length > n ? `${t.slice(0, n - 1)}…` : t; };

export function ring(pct, size = 52, stroke = 5, color = '#F5A524', label = null, center = null) {
  const p = pct == null ? 0 : Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  const r = (size - stroke * 2) / 2;
  const c = 2 * Math.PI * r;
  const svg = `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" class="os-ring-svg" aria-hidden="true">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgba(180,140,90,0.2)" stroke-width="${stroke}"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${color}" stroke-width="${stroke}" stroke-linecap="round"
      stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${(c * (1 - p / 100)).toFixed(1)}" transform="rotate(-90 ${size / 2} ${size / 2})"/></svg>`;
  return el('div', { class: 'os-ring-box', style: `width:${size}px;height:${size}px;` },
    el('div', { class: 'os-ring-svg-wrap', html: svg }),
    el('div', { class: 'os-ring-center num' }, el('strong', {}, center != null ? center : pct == null ? '—' : `${p}%`), label ? el('small', {}, label) : null));
}

// 空状态：随当前皮肤优雅展示角色小人/徽章（若皮肤关闭立绘则自动只显示文案）
export function emptyState(text, { sub = '', slot = 'empty.tea', img = null, actions = [] } = {}) {
  const src = img || skin.asset(slot);
  return el('div', { class: 'os-empty-state' },
    src && skin.can('stickers') ? el('img', { src, alt: '', loading: 'lazy', draggable: 'false' }) : null,
    el('div', { class: 'os-empty-copy' },
      el('strong', {}, text),
      sub ? el('p', {}, sub) : null,
      actions.length ? el('div', { class: 'os-inline-add-bar' }, ...actions) : null));
}

export function errorLine(msg) { return msg ? el('p', { class: 'os-err-line' }, `暂时读不到：${msg}`) : null; }

// 行内小表单：几个字段 + 保存/取消，用在抽屉里（不是满屏表单）
export function miniForm(fields, { submit = '保存', onSubmit, onCancel = null } = {}) {
  const inputs = {};
  const rows = fields.map((f) => {
    let input;
    if (f.type === 'select') {
      input = el('select', { class: 'os-clean-input' }, ...(f.options || []).map((o) => {
        const value = o && typeof o === 'object' ? o.value : o;
        const label = o && typeof o === 'object' ? (o.label ?? value) : o;
        return el('option', { value, selected: String(f.value ?? '') === String(value) || null }, label);
      }));
    } else if (f.type === 'textarea') {
      input = el('textarea', { class: 'os-clean-input', rows: f.rows || 3, placeholder: f.placeholder || '' });
      input.value = f.value ?? '';
    } else {
      input = el('input', { class: 'os-clean-input', type: f.type || 'text', placeholder: f.placeholder || '', value: f.value ?? '', step: f.step || null });
    }
    inputs[f.name] = input;
    return el('label', { class: 'os-mini-field' + (f.wide ? ' is-wide' : '') }, el('span', {}, f.label), input);
  });
  const msg = el('span', { class: 'os-muted-count' });
  const save = el('button', { type: 'submit', class: 'os-ghost-pill is-primary' }, submit);
  const form = el('form', { class: 'os-mini-form', onsubmit: async (e) => {
    e.preventDefault();
    const values = {};
    for (const f of fields) {
      const raw = inputs[f.name].value;
      if (f.required && !String(raw).trim()) { inputs[f.name].focus(); msg.textContent = `请填${f.label}`; return; }
      if (raw === '' || raw == null) continue;
      values[f.name] = f.type === 'number' ? Number(raw) : raw;
    }
    save.disabled = true; msg.textContent = '保存中…';
    try { await onSubmit(values); msg.textContent = ''; } catch (err) { msg.textContent = err.message; save.disabled = false; }
  } }, ...rows, el('div', { class: 'os-mini-acts' }, save, onCancel ? el('button', { type: 'button', class: 'os-ghost-pill', onclick: onCancel }, '取消') : null, msg));
  setTimeout(() => { const first = fields.find((f) => f.type !== 'select'); if (first) inputs[first.name]?.focus(); }, 30);
  return form;
}

export const todayIso = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};
