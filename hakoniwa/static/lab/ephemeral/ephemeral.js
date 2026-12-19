import {
  TEMPLATE_META,
  buildInstrumentHtml,
  defaultConfig,
  extractSpecFromHtml,
  getPreset,
  summarizeKvState,
} from './templates.js';

const STRICT_SRCDOC_CSP =
  "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none';";
const APPEARANCE_KEY = 'hk.space.appearance';
const LIFECYCLE_KV_KEY = '_ephemeral_lifecycle';
const KV_KEY_RE = /^[a-zA-Z0-9_.-]{1,64}$/;
const ALLOWED_MSG_TYPES = new Set(['kv.get', 'kv.set', 'context.read_safe', 'talk.tell_nijika']);

const $ = (id) => document.getElementById(id);

const tokyoDateFmt = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Tokyo',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function todayIso() {
  return tokyoDateFmt.format(new Date());
}

function addDaysIso(baseIso, days) {
  const d = new Date(`${baseIso || todayIso()}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return todayIso();
  d.setUTCDate(d.getUTCDate() + Number(days || 0));
  return d.toISOString().slice(0, 10);
}

function getSandboxThemeCss(appearance = 'dark') {
  const light = appearance === 'light';
  const vars = light
    ? 'color-scheme:light;--hk-text:#1c1b19;--hk-muted:#655f57;--hk-accent:#b37422;--hk-on-accent:#1d1408;--hk-surface:rgba(28,27,25,.055);--hk-field:#ffffff;--hk-line:rgba(28,27,25,.14)'
    : 'color-scheme:dark;--hk-text:#f4efe6;--hk-muted:#a9a095;--hk-accent:#d99b43;--hk-on-accent:#1a1207;--hk-surface:rgba(255,248,238,.06);--hk-field:rgba(255,248,238,.085);--hk-line:rgba(255,248,238,.14)';
  return `:root{${vars}}`;
}

const SANDBOX_THEME_SYNC_SCRIPT = `<script data-hk-theme-sync>
window.addEventListener('message',function(e){
  if(e.source!==window.parent||!e.data||typeof e.data!=='object')return;
  if(e.data.type==='hk-creation-theme'&&typeof e.data.css==='string'){
    var s=document.querySelector('style[data-hk-theme]');
    if(s)s.textContent=e.data.css;
  }
});
</script>`;

// 严格零信任：字节 0 前置 CSP、主题变量与只读标记，绝不依赖原始 HTML 头部
function injectSandboxDocument(codeHtml = '', { appearance = 'dark', readonly = false } = {}) {
  const raw = String(codeHtml || '').replace(/^\s*<!doctype[^>]*>/i, '');
  const head =
    `<meta charset="utf-8">` +
    `<meta name="viewport" content="width=device-width,initial-scale=1">` +
    `<meta http-equiv="Content-Security-Policy" content="${STRICT_SRCDOC_CSP}">` +
    `<style data-hk-theme>${getSandboxThemeCss(appearance)}</style>` +
    SANDBOX_THEME_SYNC_SCRIPT;
  return `<!DOCTYPE html><html lang="zh-CN" data-hk-readonly="${readonly ? '1' : '0'}"><head>${head}</head><body>${raw}</body></html>`;
}

// 严格校验不透明源（优先 Origin.from(event).opaque，回落 event.origin === 'null'）且核对 event.source
function isTrustedSandboxEvent(event, iframeEl) {
  if (!iframeEl || !iframeEl.contentWindow || event.source !== iframeEl.contentWindow) {
    return false;
  }
  if (typeof window.Origin?.from === 'function') {
    try {
      const originObj = window.Origin.from(event);
      return Boolean(originObj && originObj.opaque);
    } catch {
      return false;
    }
  }
  return event.origin === 'null';
}

async function apiJson(path, opts = {}) {
  const headers = { Accept: 'application/json', ...(opts.headers || {}) };
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  const res = await fetch(path, {
    credentials: 'same-origin',
    cache: 'no-store',
    ...opts,
    headers,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data?.detail || data?.error || `请求未成功（${res.status}）`);
    err.status = res.status;
    err.code = data?.error || '';
    throw err;
  }
  return data;
}

function makeSlug(title, prefix = 'ephem') {
  const ascii = String(title || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 20);
  const stamp = Date.now().toString(36).slice(-6);
  return ascii ? `${prefix}-${ascii}-${stamp}` : `${prefix}-${stamp}`;
}

function buildDemoSeed() {
  const today = todayIso();
  const gravityPreset = getPreset('gravity', 0);
  const ribbonPreset = getPreset('ribbon', 0);
  const trayPreset = getPreset('tray', 0);
  const archivedTrayConfig = {
    prompt: '京都三日底片里，只挑 1 格冲印装框放书桌',
    items: [
      { id: 'k1', name: '哲学之道清晨逆光', detail: 'Portra 400 · #09', note: '渠水泛着薄雾与橘红枫影', tone: 1 },
      { id: 'k2', name: '南禅寺砖拱廊阴影', detail: 'Portra 400 · #17', note: '正午光斑落在大红砖柱脚', tone: 4 },
      { id: 'k3', name: '鸭川傍晚跳石与骑车人', detail: 'Portra 400 · #24', note: '灰蓝暮色里一抹暖色车灯', tone: 0 },
      { id: 'k4', name: '雨夜先斗町灯笼倒影', detail: 'Portra 400 · #31', note: '湿润石板路把琥珀灯拉长', tone: 3 },
    ],
  };

  const makeEntry = ({ slug, title, kind, config, situation, expiresOn, status = 'active', foldedDay = '', chapterNote = '', stateSummary = '', matterAnchor = null, kv = {}, forkedFrom = '' }) => {
    const codeHtml = buildInstrumentHtml(kind, config);
    const expiredHint = Boolean(status === 'active' && expiresOn && expiresOn < today);
    return {
      id: slug,
      slug,
      kind: 'mini_tool',
      title,
      version: 1,
      code_html: codeHtml,
      versions: [{ version: 1, title, code_html: codeHtml }],
      kv: { ...kv },
      lifecycle: {
        ephemeral: true,
        status,
        template_kind: kind,
        situation,
        expires_on: expiresOn,
        expired_hint: expiredHint,
        matter_anchor: matterAnchor,
        created_day: addDaysIso(today, -2),
        folded_at: status === 'archived' ? `${foldedDay}T14:20:00Z` : '',
        folded_day: foldedDay,
        chapter_note: chapterNote,
        state_summary: stateSummary,
        forked_from: forkedFrom,
      },
    };
  };

  return [
    makeEntry({
      slug: 'demo-tokyo-rent-gravity',
      title: gravityPreset.title,
      kind: 'gravity',
      config: gravityPreset.config,
      situation: gravityPreset.situation,
      expiresOn: addDaysIso(today, 6),
      matterAnchor: { kind: 'goal', id: 'rent-2026', title: '春季换租看房清单' },
      kv: {
        gravity_state: JSON.stringify({
          selectedId: 'g1',
          points: {
            g1: { x: 78, y: 68, vetoed: false, note: '楼下就是旧书店与咖啡馆，晚上安静' },
            g2: { x: 56, y: 84, vetoed: false, note: '采光最好，坡道稍微有点累' },
            g3: { x: 60, y: 40, vetoed: false, note: '被下北泽南口严格压制，仅价格便宜' },
            g4: { x: 34, y: 58, vetoed: false, note: '直达通勤省 12 分钟' },
          },
        }),
      },
    }),
    makeEntry({
      slug: 'demo-oikawa-rehearsal-ribbon',
      title: ribbonPreset.title,
      kind: 'ribbon',
      config: ribbonPreset.config,
      situation: ribbonPreset.situation,
      expiresOn: addDaysIso(today, 3),
      kv: {
        ribbon_state: JSON.stringify({
          weights: { c1: 18, c2: 38, c3: 28, c4: 16 },
          progress: 0.42,
          totalMinutes: 15,
          pins: [
            { id: 'pin1', t: 0.36, chapterId: 'c2', note: '删减模块理由讲太快' },
          ],
        }),
      },
    }),
    makeEntry({
      slug: 'demo-vinyl-darkroom-tray',
      title: trayPreset.title,
      kind: 'tray',
      config: trayPreset.config,
      situation: trayPreset.situation,
      expiresOn: addDaysIso(today, 10),
      kv: {},
    }),
    makeEntry({
      slug: 'demo-kyoto-film-archived',
      title: '京都赏枫三日底片挑选',
      kind: 'tray',
      config: archivedTrayConfig,
      situation: '从一卷 Portra 400 里挑出唯一一格冲印 6×4 放书桌',
      expiresOn: addDaysIso(today, -6),
      status: 'archived',
      foldedDay: addDaysIso(today, -5),
      chapterNote: '最后留下了哲学之道清晨逆光那格，已经拿去冲印放进胡桃木小框。',
      stateSummary: '真选收束：哲学之道清晨逆光（3 轮二选一 · 最纠结 4.2s）',
      kv: {
        tray_state: JSON.stringify({
          leftId: '',
          rightId: '',
          queue: [],
          championId: 'k1',
          history: [
            { round: 1, leftId: 'k1', rightId: 'k2', winnerId: 'k1', loserId: 'k2', ms: 1650 },
            { round: 2, leftId: 'k1', rightId: 'k3', winnerId: 'k1', loserId: 'k3', ms: 4210 },
            { round: 3, leftId: 'k1', rightId: 'k4', winnerId: 'k1', loserId: 'k4', ms: 2380 },
          ],
        }),
      },
    }),
  ];
}

// ---- 状态与双轨存储（在线真实自留地 API / 未登录本地内存演示态） ----
const app = {
  mode: 'loading', // 'online' | 'demo'
  demoReason: 'connection',
  today: todayIso(),
  appearance: 'dark',
  active: [],
  archived: [],
  demoItems: [],
  selectedSlug: '',
  activeDetail: null,
  activeKv: {},
  urlAnchor: null,
  urlPreferredSlug: '',
  archiveLink: false,
  selectionEpoch: 0,
  urlPreferredTemplate: '',
  iframeEl: $('instrument-frame'),
};

let toastTimer = 0;
function showToast(text) {
  const el = $('toast');
  if (!el) return;
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2800);
}

function getSelectedEntry() {
  return [...app.active, ...app.archived].find((it) => it.slug === app.selectedSlug) || null;
}

function isArchivedEntry(entry) {
  return String(entry?.lifecycle?.status || '').toLowerCase() === 'archived';
}

function formatAnchorLabel(anchor) {
  if (!anchor || (!anchor.title && !anchor.kind)) return '';
  const kindMap = {
    goal: '目标',
    project: '项目',
    mail: '邮件',
    event: '日程',
    promise: '约定',
    brief: '手记',
    matter: '事项',
  };
  const prefix = kindMap[String(anchor.kind || '').toLowerCase()] || anchor.kind || '事项';
  return anchor.title ? `${prefix} · ${anchor.title}` : prefix;
}

function parseUrlContext() {
  const q = new URLSearchParams(location.search);
  const mk = (q.get('matter_kind') || '').trim();
  const mi = (q.get('matter_id') || '').trim();
  const mt = (q.get('matter_title') || '').trim();
  const dt = (q.get('date') || '').trim();
  app.urlPreferredSlug = (q.get('slug') || '').trim();
  app.archiveLink = q.get('archived') === '1' && Boolean(app.urlPreferredSlug);
  const tpl = (q.get('template') || '').trim().toLowerCase();
  if (TEMPLATE_META[tpl]) app.urlPreferredTemplate = tpl;
  if (mk || mt) {
    app.urlAnchor = {
      kind: mk || 'matter',
      id: mi,
      title: mt || mk,
      date: /^\d{4}-\d{2}-\d{2}$/.test(dt) ? dt : '',
    };
    $('anchor-banner-title').textContent = formatAnchorLabel(app.urlAnchor);
    $('anchor-banner-meta').textContent = app.urlAnchor.date ? `目标日 ${app.urlAnchor.date}` : '已带入事项中枢上下文';
    $('anchor-banner').hidden = false;
  }
}

// ---- 深浅外观一键切换（默认暖黑 #121110，同步推送给沙盒不重载） ----
function loadAppearance() {
  try {
    const saved = localStorage.getItem(APPEARANCE_KEY);
    if (saved === 'light' || saved === 'dark') return saved;
  } catch { /* ignore */ }
  return 'dark';
}

function applyAppearance(next, { persist = true } = {}) {
  const mode = next === 'light' ? 'light' : 'dark';
  app.appearance = mode;
  document.documentElement.dataset.appearance = mode;
  document.documentElement.dataset.spaceAppearance = mode;
  const btn = $('theme-toggle');
  if (btn) {
    btn.textContent = mode === 'light' ? '深色' : '浅色';
    btn.setAttribute('aria-pressed', String(mode === 'light'));
  }
  if (persist) {
    try { localStorage.setItem(APPEARANCE_KEY, mode); } catch { /* ignore */ }
  }
  if (app.iframeEl?.contentWindow) {
    try {
      app.iframeEl.contentWindow.postMessage(
        { type: 'hk-creation-theme', css: getSandboxThemeCss(mode) },
        '*',
      );
    } catch { /* ignore */ }
  }
}

// ---- 零信任沙盒挂载与四类受控消息桥 ----
function mountSandboxFrame(codeHtml, { readonly }) {
  const wrap = $('stage-frame-wrap');
  const empty = $('stage-empty');
  empty.hidden = true;
  const frame = document.createElement('iframe');
  frame.id = 'instrument-frame';
  frame.className = 'ep-frame';
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.setAttribute('referrerpolicy', 'no-referrer');
  frame.title = readonly ? '已折档情境器物（只读回看）' : '情境器物沙盒舞台';
  frame.srcdoc = injectSandboxDocument(codeHtml, {
    appearance: app.appearance,
    readonly,
  });
  app.iframeEl?.remove();
  wrap.prepend(frame);
  app.iframeEl = frame;
}

function updateSaveState(text) {
  const el = $('save-state');
  if (!el) return;
  el.textContent = text;
}

async function handleSandboxMessage(event) {
  if (!isTrustedSandboxEvent(event, app.iframeEl)) return;
  const msg = event.data;
  if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return;
  if (!ALLOWED_MSG_TYPES.has(msg.type)) return;

  const entry = getSelectedEntry();
  const slug = app.activeDetail?.slug || entry?.slug || '';
  if (!slug) return;
  const sourceWin = event.source;
  const isCurrent = () => app.iframeEl?.contentWindow === sourceWin &&
    (app.activeDetail?.slug || getSelectedEntry()?.slug || '') === slug;
  const reply = (payload) => {
    if (!isCurrent()) return;
    try { sourceWin?.postMessage(payload, '*'); } catch { /* ignore */ }
  };

  if (msg.type === 'context.read_safe') {
    const lc = entry?.lifecycle || {};
    reply({
      type: 'context.read_safe.result',
      reqId: msg.reqId,
      ok: true,
      context: {
        appearance: app.appearance,
        readonly: isArchivedEntry(entry),
        status: lc.status || 'active',
        title: app.activeDetail?.title || entry?.title || '',
        situation: lc.situation || '',
        expiresOn: lc.expires_on || '',
        foldedDay: lc.folded_day || '',
        chapterNote: lc.chapter_note || '',
        matterAnchor: lc.matter_anchor || null,
        hour: new Date().getHours(),
        isDemo: app.mode === 'demo',
      },
    });
    return;
  }

  if (msg.type === 'talk.tell_nijika') {
    const text = String(msg.text || '').replace(/\s+/g, ' ').trim().slice(0, 220);
    if (!text) return;
    $('talk-text').textContent = text;
    $('talk-bar').hidden = false;
    return;
  }

  if (msg.type === 'kv.get') {
    const key = String(msg.key || '').trim();
    if (!KV_KEY_RE.test(key) || key === LIFECYCLE_KV_KEY) {
      reply({ type: 'kv.get.result', reqId: msg.reqId, key, ok: false, value: null });
      return;
    }
    try {
      let value = app.activeKv[key] ?? null;
      if (value === null && app.mode === 'online') {
        const kvResp = await apiJson(`/api/sanctuary/creations/${encodeURIComponent(slug)}/kv`);
        if (!isCurrent()) return;
        app.activeKv = kvResp?.data && typeof kvResp.data === 'object' ? { ...kvResp.data } : {};
        value = app.activeKv[key] ?? null;
      }
      reply({ type: 'kv.get.result', reqId: msg.reqId, key, ok: true, value });
    } catch {
      reply({ type: 'kv.get.result', reqId: msg.reqId, key, ok: false, value: null });
    }
    return;
  }

  if (msg.type === 'kv.set') {
    const key = String(msg.key || '').trim();
    if (!KV_KEY_RE.test(key) || key === LIFECYCLE_KV_KEY) {
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: false, error: 'invalid_key' });
      return;
    }
    // 归档封存态强制宿主拦截：绝不写入历史章节
    if (isArchivedEntry(entry)) {
      showToast('已折档为只读历史，若要继续用请开启新一章');
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: false, error: 'archived_readonly' });
      return;
    }
    const rawVal = typeof msg.value === 'string' ? msg.value : JSON.stringify(msg.value ?? '');
    if (new Blob([rawVal]).size > 60000) {
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: false, error: 'too_large' });
      return;
    }
    if (app.mode === 'demo') {
      const target = app.demoItems.find((x) => x.slug === slug);
      if (target) target.kv[key] = rawVal;
      app.activeKv[key] = rawVal;
      updateSaveState('本地演示态 · 仅存当前会话');
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: true, localDemo: true });
      return;
    }
    updateSaveState('正在写入自留地…');
    try {
      await apiJson(`/api/sanctuary/creations/${encodeURIComponent(slug)}/kv/${encodeURIComponent(key)}`, {
        method: 'PUT',
        body: JSON.stringify({ value: rawVal }),
      });
      if (!isCurrent()) return;
      app.activeKv[key] = rawVal;
      updateSaveState('已加密写入自留地');
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: true });
    } catch (err) {
      if (!isCurrent()) return;
      updateSaveState('写入失败');
      showToast(err?.message || '保存失败，请稍后重试');
      reply({ type: 'kv.set.result', reqId: msg.reqId, key, ok: false, error: err?.code || 'save_failed' });
    }
  }
}

window.addEventListener('message', handleSandboxMessage);

// ---- 双轨数据源封装 ----
function syncDemoPartitions() {
  app.active = app.demoItems.filter((x) => !isArchivedEntry(x));
  app.archived = app.demoItems
    .filter((x) => isArchivedEntry(x))
    .sort((a, b) => String(b.lifecycle?.folded_at || '').localeCompare(String(a.lifecycle?.folded_at || '')));
}

function updateModeChrome() {
  const isDemo = app.mode === 'demo';
  const pill = $('mode-pill');
  pill.hidden = isDemo;
  if (!isDemo) pill.textContent = '加密自留地已连接';
  $('demo-note').hidden = !isDemo;
  if (!isDemo) return;
  const isSignedOut = app.demoReason === 'signed-out';
  $('demo-login').hidden = !isSignedOut;
  $('retry-online').textContent = isSignedOut ? '登录后连接' : '重新连接';
  const lead = isSignedOut
    ? (app.archiveLink ? '登录箱庭后可打开原章；这里是试玩' : '试玩模式')
    : app.demoReason === 'forbidden' ? '当前账号无权查看正式章节' : '连接暂时失败';
  $('demo-copy').textContent = `${lead} · 演示操作不会保存到箱庭`;
}

async function refreshList({ preferSlug = '' } = {}) {
  const previousMode = app.mode;
  const wasDemo = previousMode === 'demo';
  try {
    const data = await apiJson('/api/sanctuary/ephemeral?limit=80');
    app.mode = 'online';
    app.today = data?.today || todayIso();
    const rawActive = Array.isArray(data?.active) ? data.active : [];
    // 优先将带有一次性情境器物元数据的条目置前
    app.active = [
      ...rawActive.filter((x) => x?.lifecycle?.ephemeral),
      ...rawActive.filter((x) => !x?.lifecycle?.ephemeral),
    ];
    app.archived = Array.isArray(data?.archived) ? data.archived : [];
  } catch (err) {
    app.mode = 'demo';
    app.demoReason = err?.status === 401 ? 'signed-out' : err?.status === 403 ? 'forbidden' : 'connection';
    if (wasDemo) {
      // 重试没有连上时，不卸载正在试玩的舞台。
      updateModeChrome();
      return;
    }
    app.today = todayIso();
    if (!app.demoItems.length) app.demoItems = buildDemoSeed();
    syncDemoPartitions();
  }
  if (previousMode !== 'loading' && previousMode !== app.mode) {
    ++app.selectionEpoch;
    clearOpenStage();
    setSelectionNotice();
    renderEmptyStage();
  }
  updateModeChrome();
  renderRail();

  const all = [...app.active, ...app.archived];
  const wantSlug = wasDemo && app.mode === 'online'
    ? app.urlPreferredSlug : preferSlug || app.selectedSlug || app.urlPreferredSlug;
  if (app.mode === 'online' && app.archiveLink && wantSlug === app.urlPreferredSlug) {
    await selectLinkedArchive(wantSlug);
    return;
  }
  const pick = (wantSlug && all.find((x) => x.slug === wantSlug)) || app.active[0] || app.archived[0] || null;
  if (pick) {
    await selectInstrument(pick.slug);
  } else {
    app.selectedSlug = '';
    app.activeDetail = null;
    app.activeKv = {};
    renderEmptyStage();
  }
}

function clearOpenStage() {
  app.iframeEl?.remove();
  app.iframeEl = null;
  $('talk-bar').hidden = true;
  app.selectedSlug = '';
  app.activeDetail = null;
  app.activeKv = {};
}

function showArchiveUnavailable(message, { retry = false } = {}) {
  clearOpenStage();
  renderRail();
  setSelectionNotice();
  renderEmptyStage(message, retry ? () => void selectLinkedArchive(app.urlPreferredSlug) : null);
}

async function selectLinkedArchive(slug) {
  if (app.archived.some(item => item.slug === slug)) {
    await selectInstrument(slug, { fromArchiveLink: true });
    return;
  }
  const epoch = ++app.selectionEpoch;
  if (slug.length > 120 || /^\d+$/.test(slug) || /[\/?#]/.test(slug)) {
    showArchiveUnavailable('这个旧章节链接无效');
    return;
  }
  try {
    const path = `/api/sanctuary/creations/${encodeURIComponent(slug)}`;
    const [detail, kvResp] = await Promise.all([apiJson(path), apiJson(`${path}/kv`)]);
    if (epoch !== app.selectionEpoch) return;
    const kv = kvResp?.data && typeof kvResp.data === 'object' ? kvResp.data : {};
    let lifecycle;
    try { lifecycle = JSON.parse(kv[LIFECYCLE_KV_KEY] || 'null'); } catch { lifecycle = null; }
    if (detail?.slug !== slug || detail.is_sample || !isArchivedEntry({ lifecycle })) {
      showArchiveUnavailable('没有找到链接对应的封存章节');
      return;
    }
    app.archived = [{ ...detail, lifecycle }, ...app.archived];
    await selectInstrument(slug, { fromArchiveLink: true, loaded: [detail, kvResp] });
  } catch (err) {
    if (epoch !== app.selectionEpoch) return;
    if (err?.status === 404) showArchiveUnavailable('没有找到链接对应的封存章节');
    else if (err?.status === 401 || err?.status === 403) showArchiveUnavailable('目前没有权限查看这个封存章节');
    else showArchiveUnavailable('暂时打不开这个封存章节', { retry: true });
  }
}

function setSelectionNotice(text = '', retry = null, loading = false) {
  const button = $('selection-retry');
  $('selection-note').hidden = !text;
  $('selection-status').textContent = text;
  if (loading) {
    if (!button.hidden) button.setAttribute('aria-disabled', 'true');
    return;
  }
  button.removeAttribute('aria-disabled');
  button.hidden = !retry;
  button.onclick = retry ? () => { if (button.getAttribute('aria-disabled') !== 'true') retry(); } : null;
}

async function selectInstrument(slug, { fromArchiveLink = false, loaded = null, fromRetry = false } = {}) {
  const entry = [...app.active, ...app.archived].find((x) => x.slug === slug);
  if (!entry) return;
  const epoch = ++app.selectionEpoch;
  const fromDrawer = $('rail').classList.contains('is-open');
  closeMobileRail();
  let detail, kv;
  if (app.mode === 'demo') {
    detail = app.demoItems.find((x) => x.slug === slug) || entry;
    kv = detail.kv;
  } else {
    setSelectionNotice(`正在打开「${entry.title || slug}」…`, null, fromRetry);
    try {
      const [item, kvResp] = loaded || await Promise.all([
        apiJson(`/api/sanctuary/creations/${encodeURIComponent(slug)}`),
        apiJson(`/api/sanctuary/creations/${encodeURIComponent(slug)}/kv`),
      ]);
      if (epoch !== app.selectionEpoch) return;
      if (item?.slug !== slug || !kvResp?.data || typeof kvResp.data !== 'object' || Array.isArray(kvResp.data)) throw new Error('Invalid chapter receipt');
      detail = item;
      kv = kvResp.data;
    } catch (err) {
      if (epoch !== app.selectionEpoch) return;
      if (err?.status === 401 || err?.status === 403) {
        showArchiveUnavailable(fromArchiveLink ? '目前没有权限查看这个封存章节' : '目前没有权限查看这个章节');
      } else if (fromArchiveLink) {
        showArchiveUnavailable('暂时打不开这个封存章节', { retry: true });
      } else {
        if (!app.activeDetail) renderEmptyStage('还没有打开章节');
        setSelectionNotice(`没能打开「${entry.title || slug}」。`, () => void selectInstrument(slug, { fromRetry: true }));
      }
      return;
    }
  }
  const focused = document.activeElement;
  const stageFocus = (fromDrawer && focused === $('rail-toggle')) || (fromRetry && focused === $('selection-retry'));
  const railFocus = focused?.dataset.slug === slug;
  app.selectedSlug = slug;
  app.activeDetail = detail;
  app.activeKv = { ...kv };
  $('talk-bar').hidden = true;
  setSelectionNotice();
  renderRail();
  renderStage(entry);
  if (stageFocus) $('stage-title').focus({ preventScroll: true });
  else if (railFocus) $('rail').querySelector('.ep-item.is-selected')?.focus({ preventScroll: true });
}

// ---- 目录与舞台渲染 ----
function renderListSection(container, items, { archived }) {
  if (!items.length) {
    const p = document.createElement('p');
    p.className = 'ep-list-empty';
    p.textContent = archived ? '折档后的章节会静静收在这里。' : '此刻没有正在用的情境器物。';
    container.replaceChildren(p);
    return;
  }
  container.replaceChildren(...items.map((it) => {
    const lc = it.lifecycle || {};
    const tpl = TEMPLATE_META[lc.template_kind];
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `ep-item${it.slug === app.selectedSlug ? ' is-selected' : ''}${archived ? ' is-archived' : ''}`;
    btn.dataset.slug = it.slug;

    const top = document.createElement('div');
    top.className = 'ep-item-top';
    const title = document.createElement('span');
    title.className = 'ep-item-title';
    title.textContent = it.title || it.slug;
    const ver = document.createElement('span');
    ver.className = 'ep-ver ep-num';
    ver.textContent = `v${it.version || 1}`;
    top.append(title, ver);

    const sub = document.createElement('div');
    sub.className = 'ep-item-sub';
    const formName = tpl ? tpl.short : '自定义器物';
    const parts = [formName];
    if (archived && lc.folded_day) {
      parts.push(`折入 ${lc.folded_day}`);
    } else if (lc.expired_hint && lc.expires_on) {
      const span = document.createElement('span');
      span.className = 'ep-item-flag';
      span.textContent = `${formName} · 已过 ${lc.expires_on}`;
      sub.append(span);
    } else if (lc.expires_on) {
      parts.push(`止期 ${lc.expires_on}`);
    } else if (lc.matter_anchor?.title) {
      parts.push(lc.matter_anchor.title);
    }
    if (!sub.childNodes.length) sub.textContent = parts.join(' · ');

    btn.append(top, sub);
    btn.addEventListener('click', () => selectInstrument(it.slug));
    return btn;
  }));
}

function renderRail() {
  $('active-count').textContent = String(app.active.length);
  $('archived-count').textContent = String(app.archived.length);
  $('mobile-count').textContent = String(app.active.length + app.archived.length);
  renderListSection($('active-list'), app.active, { archived: false });
  renderListSection($('archived-list'), app.archived, { archived: true });
}

function renderEmptyStage(message = '', retry = null) {
  $('stage-head').hidden = true;
  $('archive-banner').hidden = true;
  $('expired-banner').hidden = true;
  if (app.iframeEl) app.iframeEl.hidden = true;
  const empty = $('stage-empty');
  empty.hidden = false;
  const grid = $('starter-grid');
  empty.querySelector('h2').textContent = message || '选一件情境器物，或直接新开一章';
  if (message) {
    grid.replaceChildren();
    if (retry) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'ep-pill';
      button.textContent = '重试打开原章';
      button.addEventListener('click', () => { button.disabled = true; retry(); });
      grid.append(button);
    }
    return;
  }
  grid.replaceChildren(...Object.values(TEMPLATE_META).map((tpl) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ep-starter-btn';
    const st = document.createElement('strong');
    st.textContent = tpl.name;
    const sp = document.createElement('span');
    sp.textContent = tpl.brief;
    btn.append(st, sp);
    btn.addEventListener('click', () => openSpawnDialog(tpl.kind));
    return btn;
  }));
}

function renderStage(entry) {
  const detail = app.activeDetail || entry;
  const lc = entry.lifecycle || {};
  const archived = isArchivedEntry(entry);
  const spec = extractSpecFromHtml(detail.code_html || '');
  const tplKey = spec?.templateKind || lc.template_kind || 'custom';
  const tpl = TEMPLATE_META[tplKey];

  $('stage-head').hidden = false;
  $('stage-title').textContent = detail.title || entry.title || '';
  $('stage-version').textContent = `v${detail.version || entry.version || 1}`;
  $('stage-form-tag').textContent = tpl ? tpl.name : '自留地器物';

  const metaParts = [];
  if (lc.situation) metaParts.push(lc.situation);
  if (lc.matter_anchor) metaParts.push(`锚定：${formatAnchorLabel(lc.matter_anchor)}`);
  if (!archived && lc.expires_on) metaParts.push(`自然止期 ${lc.expires_on}`);
  if (lc.forked_from) metaParts.push('沿用旧骨架开启');
  $('stage-meta').textContent = metaParts.join(' · ');

  $('evolve-btn').hidden = archived;
  $('revert-btn').hidden = archived || Number(detail.version || 1) <= 1;
  $('fold-btn').hidden = archived;
  $('reopen-btn').hidden = !archived;

  if (archived) {
    const dayStr = lc.folded_day || app.today;
    $('archive-banner-lead').textContent = `已折入 ${dayStr} 日页 · 原件与全部数据保留未删除`;
    const noteEl = $('archive-banner-note');
    noteEl.textContent = lc.chapter_note ? `结语：「${lc.chapter_note}」` : '';
    noteEl.hidden = !lc.chapter_note;
    const sumEl = $('archive-banner-summary');
    sumEl.textContent = lc.state_summary || '';
    sumEl.hidden = !lc.state_summary;
    $('archive-banner').hidden = false;
    $('expired-banner').hidden = true;
    updateSaveState('只读封存');
  } else {
    $('archive-banner').hidden = true;
    if (lc.expired_hint && lc.expires_on) {
      $('expired-banner-text').textContent = `自然止期（${lc.expires_on}）已过，如果这件事已经告一段落，可以折进日页封存。`;
      $('expired-banner').hidden = false;
    } else {
      $('expired-banner').hidden = true;
    }
    updateSaveState(app.mode === 'demo' ? '仅本地演示态' : '加密自留地同步');
  }

  mountSandboxFrame(detail.code_html || '', { readonly: archived });
}

// ---- 可复用形态结构编辑器（同时用于 Spawn 新建与 Evolve 原地调整，保留条目 id 绝不丢 KV） ----
function makeEl(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    n.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return n;
}

function renderConfigEditor(container, kind, config) {
  container.replaceChildren();
  if (kind === 'gravity') {
    const axes = makeEl('div', { class: 'ep-grid-2' },
      makeEl('label', { class: 'ep-field' },
        makeEl('span', { class: 'ep-label' }, '横轴左端'),
        makeEl('input', { type: 'text', value: config.xLeft || '', maxlength: 24, oninput: (e) => { config.xLeft = e.target.value; } }),
      ),
      makeEl('label', { class: 'ep-field' },
        makeEl('span', { class: 'ep-label' }, '横轴右端（期望侧）'),
        makeEl('input', { type: 'text', value: config.xRight || '', maxlength: 24, oninput: (e) => { config.xRight = e.target.value; } }),
      ),
      makeEl('label', { class: 'ep-field' },
        makeEl('span', { class: 'ep-label' }, '纵轴下端'),
        makeEl('input', { type: 'text', value: config.yBottom || '', maxlength: 24, oninput: (e) => { config.yBottom = e.target.value; } }),
      ),
      makeEl('label', { class: 'ep-field' },
        makeEl('span', { class: 'ep-label' }, '纵轴上端（期望侧）'),
        makeEl('input', { type: 'text', value: config.yTop || '', maxlength: 24, oninput: (e) => { config.yTop = e.target.value; } }),
      ),
    );
    const listWrap = makeEl('div', { class: 'ep-row-list' });
    const paintRows = () => {
      listWrap.replaceChildren(...config.items.map((it, idx) =>
        makeEl('div', { class: 'ep-edit-row' },
          makeEl('input', { type: 'text', value: it.name || '', maxlength: 32, placeholder: '候选名称', oninput: (e) => { it.name = e.target.value; } }),
          makeEl('input', { type: 'text', value: it.detail || '', maxlength: 48, placeholder: '一句客观条件（租金 / 特点）', oninput: (e) => { it.detail = e.target.value; } }),
          makeEl('button', {
            type: 'button',
            class: 'ep-rm-btn',
            'aria-label': '移除这一项',
            disabled: config.items.length <= 2,
            onclick: () => { config.items.splice(idx, 1); paintRows(); },
          }, '×'),
        ),
      ));
    };
    paintRows();
    const head = makeEl('div', { class: 'ep-subhead' },
      makeEl('span', { class: 'ep-label' }, '候选圆点'),
      makeEl('button', {
        type: 'button',
        class: 'ep-mini-chip',
        onclick: () => {
          if (config.items.length >= 10) return;
          config.items.push({
            id: `g_${Date.now().toString(36).slice(-4)}${config.items.length}`,
            name: `新候选 ${config.items.length + 1}`,
            detail: '',
            x: 32 + ((config.items.length * 17) % 46),
            y: 34 + ((config.items.length * 19) % 44),
          });
          paintRows();
        },
      }, '+ 加一个候选'),
    );
    container.append(axes, head, listWrap);
    return;
  }

  if (kind === 'ribbon') {
    const mins = makeEl('label', { class: 'ep-field' },
      makeEl('span', { class: 'ep-label' }, '总时长（分钟）'),
      makeEl('input', {
        type: 'number',
        min: 2,
        max: 90,
        value: Number(config.totalMinutes || 15),
        oninput: (e) => { config.totalMinutes = Math.max(2, Math.min(90, Number(e.target.value) || 15)); },
      }),
    );
    const listWrap = makeEl('div', { class: 'ep-row-list' });
    const paintRows = () => {
      listWrap.replaceChildren(...config.chapters.map((ch, idx) =>
        makeEl('div', { class: 'ep-edit-row is-ribbon' },
          makeEl('input', { type: 'text', value: ch.title || '', maxlength: 28, placeholder: '章节名', oninput: (e) => { ch.title = e.target.value; } }),
          makeEl('input', { type: 'text', value: ch.question || '', maxlength: 90, placeholder: '过渡点可能被追问的一句话', oninput: (e) => { ch.question = e.target.value; } }),
          makeEl('input', { type: 'number', min: 5, max: 80, value: Math.round(Number(ch.weight || 25)), 'aria-label': '比例权重', oninput: (e) => { ch.weight = Math.max(5, Number(e.target.value) || 15); } }),
          makeEl('button', {
            type: 'button',
            class: 'ep-rm-btn',
            'aria-label': '移除该段',
            disabled: config.chapters.length <= 2,
            onclick: () => { config.chapters.splice(idx, 1); paintRows(); },
          }, '×'),
        ),
      ));
    };
    paintRows();
    const head = makeEl('div', { class: 'ep-subhead' },
      makeEl('span', { class: 'ep-label' }, '章节与过渡追问（右侧数字为初始占比）'),
      makeEl('button', {
        type: 'button',
        class: 'ep-mini-chip',
        onclick: () => {
          if (config.chapters.length >= 8) return;
          config.chapters.push({
            id: `c_${Date.now().toString(36).slice(-4)}${config.chapters.length}`,
            title: `新章节 ${config.chapters.length + 1}`,
            question: '这一段最重要的一个事实是什么？',
            weight: 20,
          });
          paintRows();
        },
      }, '+ 加一段'),
    );
    container.append(mins, head, listWrap);
    return;
  }

  // tray
  const promptField = makeEl('label', { class: 'ep-field' },
    makeEl('span', { class: 'ep-label' }, '看片台发问'),
    makeEl('input', {
      type: 'text',
      value: config.prompt || '如果只能留一张，留哪张？',
      maxlength: 60,
      oninput: (e) => { config.prompt = e.target.value; },
    }),
  );
  const listWrap = makeEl('div', { class: 'ep-row-list' });
  const paintRows = () => {
    listWrap.replaceChildren(...config.items.map((it, idx) =>
      makeEl('div', { class: 'ep-edit-row' },
        makeEl('input', { type: 'text', value: it.name || '', maxlength: 44, placeholder: '对象名称', oninput: (e) => { it.name = e.target.value; } }),
        makeEl('input', { type: 'text', value: it.detail || '', maxlength: 56, placeholder: '规格 / 价格 / 氛围细节', oninput: (e) => { it.detail = e.target.value; } }),
        makeEl('button', {
          type: 'button',
          class: 'ep-rm-btn',
          'aria-label': '移除候选',
          disabled: config.items.length <= 2,
          onclick: () => { config.items.splice(idx, 1); paintRows(); },
        }, '×'),
      ),
    ));
  };
  paintRows();
  const head = makeEl('div', { class: 'ep-subhead' },
    makeEl('span', { class: 'ep-label' }, '待淘汰对象'),
    makeEl('button', {
      type: 'button',
      class: 'ep-mini-chip',
      onclick: () => {
        if (config.items.length >= 12) return;
        config.items.push({
          id: `t_${Date.now().toString(36).slice(-4)}${config.items.length}`,
          name: `新候选 ${config.items.length + 1}`,
          detail: '',
          note: '',
          tone: config.items.length % 6,
        });
        paintRows();
      },
    }, '+ 加一张'),
  );
  container.append(promptField, head, listWrap);
}

// ---- 阶段 1：Spawn 新开一章 ----
const spawnState = { kind: 'gravity', presetIdx: 0, config: defaultConfig('gravity', 0), anchor: null };

function chooseSpawnKind(kind) {
  if (kind === spawnState.kind) return;
  spawnState.kind = kind;
  applySpawnPreset(0);
}

function syncSpawnFormUi() {
  const formPicker = $('spawn-forms');
  if (!formPicker.childElementCount) {
    formPicker.append(...Object.values(TEMPLATE_META).map((tpl) => makeEl('button', {
      type: 'button',
      role: 'radio',
      'data-kind': tpl.kind,
      class: 'ep-form-opt',
      onclick: () => chooseSpawnKind(tpl.kind),
    }, makeEl('strong', {}, tpl.name), makeEl('span', {}, tpl.brief))));
    formPicker.addEventListener('keydown', (event) => {
      if (event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey) return;
      const choices = [...formPicker.children];
      const current = choices.indexOf(event.target);
      if (current < 0) return;
      const step = ['ArrowRight', 'ArrowDown'].includes(event.key) ? 1
        : ['ArrowLeft', 'ArrowUp'].includes(event.key) ? -1 : 0;
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? choices.length - 1
        : step ? (current + step + choices.length) % choices.length : -1;
      if (next < 0) return;
      event.preventDefault();
      chooseSpawnKind(choices[next].dataset.kind);
      choices[next].focus();
    });
  }
  for (const button of formPicker.children) {
    const active = button.dataset.kind === spawnState.kind;
    button.classList.toggle('is-selected', active);
    button.setAttribute('aria-checked', String(active));
    button.tabIndex = active ? 0 : -1;
  }

  const picker = $('spawn-presets');
  if (picker.dataset.kind !== spawnState.kind) {
    const meta = TEMPLATE_META[spawnState.kind];
    picker.replaceChildren(...meta.presets.map((preset, idx) => makeEl('button', {
      type: 'button',
      class: 'ep-mini-chip',
      onclick: () => { if (spawnState.presetIdx !== idx) applySpawnPreset(idx); },
    }, preset.label)));
    picker.dataset.kind = spawnState.kind;
  }
  [...picker.children].forEach((button, idx) => {
    const active = idx === spawnState.presetIdx;
    button.classList.toggle('is-on', active);
    button.setAttribute('aria-pressed', String(active));
  });

  const anchorBox = $('spawn-anchor-box');
  if (spawnState.anchor) {
    anchorBox.hidden = false;
    $('spawn-anchor-label').textContent = formatAnchorLabel(spawnState.anchor);
  } else {
    anchorBox.hidden = true;
  }
  renderConfigEditor($('spawn-config-editor'), spawnState.kind, spawnState.config);
}

function applySpawnPreset(presetIdx, { preserveAnchorTitle = false } = {}) {
  spawnState.presetIdx = presetIdx;
  const preset = getPreset(spawnState.kind, presetIdx);
  spawnState.config = defaultConfig(spawnState.kind, presetIdx);
  if (!preserveAnchorTitle) {
    $('spawn-name').value = spawnState.anchor?.title
      ? `${spawnState.anchor.title} · ${TEMPLATE_META[spawnState.kind].short}`
      : preset.title;
    $('spawn-situation').value = spawnState.anchor?.title
      ? `围绕「${spawnState.anchor.title}」的短期推演`
      : preset.situation;
  }
  syncSpawnFormUi();
}

function openSpawnDialog(kind = '', { useUrlAnchor = false } = {}) {
  spawnState.kind = TEMPLATE_META[kind] ? kind : (app.urlPreferredTemplate || 'gravity');
  spawnState.anchor = useUrlAnchor && app.urlAnchor
    ? { kind: app.urlAnchor.kind, id: app.urlAnchor.id, title: app.urlAnchor.title }
    : null;
  $('spawn-expires').value = (useUrlAnchor && app.urlAnchor?.date) || addDaysIso(app.today, 7);
  applySpawnPreset(0);
  $('spawn-dialog').showModal();
  $('spawn-name').focus();
}

$('spawn-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const title = $('spawn-name').value.trim();
  if (!title) return;
  const situation = $('spawn-situation').value.trim();
  const expiresOn = $('spawn-expires').value.trim();
  const codeHtml = buildInstrumentHtml(spawnState.kind, spawnState.config);
  const submitBtn = $('spawn-submit');
  submitBtn.disabled = true;

  try {
    let createdSlug = '';
    if (app.mode === 'online') {
      const resp = await apiJson('/api/sanctuary/ephemeral/spawn', {
        method: 'POST',
        body: JSON.stringify({
          title,
          code_html: codeHtml,
          template_kind: spawnState.kind,
          situation,
          expires_on: expiresOn,
          matter_anchor: spawnState.anchor,
        }),
      });
      createdSlug = resp?.creation?.slug || '';
    } else {
      createdSlug = makeSlug(title, spawnState.kind);
      const entry = {
        id: createdSlug,
        slug: createdSlug,
        kind: 'mini_tool',
        title,
        version: 1,
        code_html: codeHtml,
        versions: [{ version: 1, title, code_html: codeHtml }],
        kv: {},
        lifecycle: {
          ephemeral: true,
          status: 'active',
          template_kind: spawnState.kind,
          situation,
          expires_on: expiresOn,
          expired_hint: Boolean(expiresOn && expiresOn < app.today),
          matter_anchor: spawnState.anchor,
          created_day: app.today,
          folded_at: '',
          folded_day: '',
          chapter_note: '',
          state_summary: '',
          forked_from: '',
        },
      };
      app.demoItems.unshift(entry);
      syncDemoPartitions();
    }
    $('spawn-dialog').close();
    showToast(`已生成「${title}」`);
    if (app.mode === 'online') await refreshList({ preferSlug: createdSlug });
    else { renderRail(); await selectInstrument(createdSlug); }
  } catch (err) {
    showToast(err?.message || '生成失败');
  } finally {
    submitBtn.disabled = false;
  }
});

// ---- 阶段 3：Evolve 原地调整结构 & Revert 退回上一版（完整保留 KV） ----
const evolveState = { kind: 'gravity', config: null, rawCustom: false };

function openEvolveDialog() {
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail || isArchivedEntry(entry)) return;
  const spec = extractSpecFromHtml(detail.code_html || '');
  $('evolve-name').value = detail.title || entry.title || '';
  $('evolve-sub').textContent = `当前 v${detail.version || 1} → 将保存为 v${Number(detail.version || 1) + 1}，你在器物里留下的全部状态完整保留。`;
  const editor = $('evolve-config-editor');
  if (spec) {
    evolveState.rawCustom = false;
    evolveState.kind = spec.templateKind;
    evolveState.config = JSON.parse(JSON.stringify(spec.config));
    renderConfigEditor(editor, evolveState.kind, evolveState.config);
  } else {
    evolveState.rawCustom = true;
    evolveState.kind = 'custom';
    evolveState.config = null;
    editor.replaceChildren(makeEl('p', { class: 'ep-dialog-note' }, '这件自定义器物不包含结构元数据，当前可直接修改标题并保留全部 KV 数据。'));
  }
  $('evolve-dialog').showModal();
  $('evolve-name').focus();
}

$('evolve-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail || isArchivedEntry(entry)) return;
  const nextTitle = $('evolve-name').value.trim();
  if (!nextTitle) return;
  const nextHtml = evolveState.rawCustom
    ? detail.code_html
    : buildInstrumentHtml(evolveState.kind, evolveState.config);

  const submitBtn = $('evolve-submit');
  submitBtn.disabled = true;
  try {
    if (app.mode === 'online') {
      await apiJson(`/api/sanctuary/creations/${encodeURIComponent(detail.slug)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          title: nextTitle,
          code_html: nextHtml,
          base_version: Number(detail.version || 1),
        }),
      });
      $('evolve-dialog').close();
      showToast('已更新结构，操作数据完整保留');
      await refreshList({ preferSlug: detail.slug });
    } else {
      const target = app.demoItems.find((x) => x.slug === detail.slug);
      if (target) {
        target.versions.push({ version: target.version, title: target.title, code_html: target.code_html });
        target.version += 1;
        target.title = nextTitle;
        target.code_html = nextHtml;
      }
      $('evolve-dialog').close();
      showToast(`已更新为 v${target?.version || 2}，操作数据完整保留`);
      renderRail();
      await selectInstrument(detail.slug);
    }
  } catch (err) {
    showToast(err?.message || '更新失败');
  } finally {
    submitBtn.disabled = false;
  }
});

async function handleRevert() {
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail || isArchivedEntry(entry) || Number(detail.version || 1) <= 1) return;
  const btn = $('revert-btn');
  btn.disabled = true;
  try {
    if (app.mode === 'online') {
      const r = await apiJson(`/api/sanctuary/creations/${encodeURIComponent(detail.slug)}/revert`, {
        method: 'POST',
        body: '{}',
      });
      showToast(`已退回到第 ${r?.reverted_to || Number(detail.version) - 1} 版结构，操作数据未丢失`);
      await refreshList({ preferSlug: detail.slug });
    } else {
      const target = app.demoItems.find((x) => x.slug === detail.slug);
      if (target && target.versions.length > 0) {
        const prev = target.versions[target.versions.length - 1];
        const snapCurr = { version: target.version, title: target.title, code_html: target.code_html };
        target.versions.pop();
        target.versions.unshift(snapCurr);
        target.version += 1;
        target.title = prev.title;
        target.code_html = prev.code_html;
        showToast(`已退回 v${prev.version} 的结构，KV 操作数据完整保留`);
        renderRail();
        await selectInstrument(target.slug);
      }
    }
  } catch (err) {
    showToast(err?.message || '退回失败');
  } finally {
    btn.disabled = false;
  }
}

// ---- 阶段 4 & 5：Fold 折进日页（绝不删除）与只读回看 ----
function openFoldDialog() {
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail || isArchivedEntry(entry)) return;
  const spec = extractSpecFromHtml(detail.code_html || '');
  const kind = spec?.templateKind || entry.lifecycle?.template_kind || 'custom';
  const autoSummary = spec ? summarizeKvState(kind, spec.config, app.activeKv) : '';
  $('fold-note').value = '';
  $('fold-summary').value = autoSummary;
  $('fold-day').value = app.today;
  $('fold-dialog').showModal();
  $('fold-note').focus();
}

$('fold-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail) return;
  const chapterNote = $('fold-note').value.trim();
  const stateSummary = $('fold-summary').value.trim();
  const foldedDay = $('fold-day').value.trim() || app.today;
  const btn = $('fold-submit');
  btn.disabled = true;

  try {
    if (app.mode === 'online') {
      await apiJson(`/api/sanctuary/ephemeral/${encodeURIComponent(detail.slug)}/fold`, {
        method: 'POST',
        body: JSON.stringify({
          chapter_note: chapterNote,
          state_summary: stateSummary,
          folded_day: foldedDay,
        }),
      });
      $('fold-dialog').close();
      showToast(`已折入 ${foldedDay} 日页 · 原件与全部数据保留未删除`);
      await refreshList({ preferSlug: detail.slug });
    } else {
      const target = app.demoItems.find((x) => x.slug === detail.slug);
      if (target) {
        target.lifecycle = {
          ...target.lifecycle,
          status: 'archived',
          expired_hint: false,
          folded_at: new Date().toISOString(),
          folded_day: foldedDay,
          chapter_note: chapterNote,
          state_summary: stateSummary,
        };
      }
      syncDemoPartitions();
      $('fold-dialog').close();
      showToast(`已折入 ${foldedDay} 日页 · 原件与全部数据保留未删除`);
      renderRail();
      await selectInstrument(detail.slug);
    }
  } catch (err) {
    showToast(err?.message || '折档失败');
  } finally {
    btn.disabled = false;
  }
});

// ---- 阶段 6：Reopen 用已折档骨架开新的一章（旧归档毫发无损） ----
function openReopenDialog() {
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail) return;
  const baseTitle = String(detail.title || entry.title || '').replace(/\s*·\s*新一章$/, '');
  $('reopen-name').value = `${baseTitle} · 新一章`;
  $('reopen-situation').value = entry.lifecycle?.situation || '';
  $('reopen-expires').value = addDaysIso(app.today, 7);
  $('reopen-dialog').showModal();
  $('reopen-name').focus();
}

$('reopen-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const entry = getSelectedEntry();
  const detail = app.activeDetail;
  if (!entry || !detail) return;
  const title = $('reopen-name').value.trim();
  if (!title) return;
  const situation = $('reopen-situation').value.trim();
  const expiresOn = $('reopen-expires').value.trim();
  const btn = $('reopen-submit');
  btn.disabled = true;

  try {
    let nextSlug = '';
    if (app.mode === 'online') {
      const resp = await apiJson(`/api/sanctuary/ephemeral/${encodeURIComponent(detail.slug)}/reopen`, {
        method: 'POST',
        body: JSON.stringify({
          title,
          situation,
          expires_on: expiresOn,
        }),
      });
      nextSlug = resp?.creation?.slug || '';
      $('reopen-dialog').close();
      showToast('已用骨架开启新一章，旧归档保持原样不动');
      await refreshList({ preferSlug: nextSlug });
    } else {
      nextSlug = makeSlug(title, entry.lifecycle?.template_kind || 'ephem');
      const fresh = {
        id: nextSlug,
        slug: nextSlug,
        kind: detail.kind || 'mini_tool',
        title,
        version: 1,
        code_html: detail.code_html,
        versions: [{ version: 1, title, code_html: detail.code_html }],
        kv: {}, // 全新空白操作态，旧归档 KV 丝毫不动
        lifecycle: {
          ephemeral: true,
          status: 'active',
          template_kind: entry.lifecycle?.template_kind || 'custom',
          situation,
          expires_on: expiresOn,
          expired_hint: Boolean(expiresOn && expiresOn < app.today),
          matter_anchor: entry.lifecycle?.matter_anchor || null,
          created_day: app.today,
          folded_at: '',
          folded_day: '',
          chapter_note: '',
          state_summary: '',
          forked_from: detail.slug,
        },
      };
      app.demoItems.unshift(fresh);
      syncDemoPartitions();
      $('reopen-dialog').close();
      showToast('已用骨架开启新一章，旧归档保持原样不动');
      renderRail();
      await selectInstrument(nextSlug);
    }
  } catch (err) {
    showToast(err?.message || '开启新一章失败');
  } finally {
    btn.disabled = false;
  }
});

// ---- 移动端抽屉与交互事件绑定 ----
const mobileRailLayout = window.matchMedia('(max-width: 860px)');

function openMobileRail() {
  if (!mobileRailLayout.matches) return;
  const rail = $('rail');
  rail.classList.add('is-open');
  rail.setAttribute('role', 'dialog');
  rail.setAttribute('aria-modal', 'true');
  $('rail-backdrop').hidden = false;
  $('rail-toggle').setAttribute('aria-expanded', 'true');
  $('rail-close').focus();
}

function closeMobileRail() {
  const rail = $('rail');
  if (!rail.classList.contains('is-open')) return;
  if (mobileRailLayout.matches) $('rail-toggle').focus({ preventScroll: true });
  rail.classList.remove('is-open');
  rail.removeAttribute('role');
  rail.removeAttribute('aria-modal');
  $('rail-backdrop').hidden = true;
  $('rail-toggle').setAttribute('aria-expanded', 'false');
}

$('rail-toggle').addEventListener('click', () => {
  if ($('rail').classList.contains('is-open')) closeMobileRail();
  else openMobileRail();
});
$('rail-close').addEventListener('click', closeMobileRail);
$('rail-backdrop').addEventListener('click', closeMobileRail);
mobileRailLayout.addEventListener('change', (ev) => {
  if (!ev.matches) closeMobileRail();
});
$('rail').addEventListener('keydown', (ev) => {
  if (!$('rail').classList.contains('is-open')) return;
  if (ev.key === 'Escape') {
    ev.preventDefault();
    closeMobileRail();
    return;
  }
  if (ev.key !== 'Tab') return;
  const first = $('rail-close');
  const last = [...$('rail').querySelectorAll('button:not([disabled])')].at(-1);
  if ((ev.shiftKey && document.activeElement === first) ||
      (!ev.shiftKey && document.activeElement === last)) {
    ev.preventDefault();
    (ev.shiftKey ? last : first)?.focus();
  }
});

$('theme-toggle').addEventListener('click', () => {
  applyAppearance(app.appearance === 'light' ? 'dark' : 'light');
});

$('retry-online').addEventListener('click', async () => {
  const retry = $('retry-online');
  if (retry.getAttribute('aria-disabled') === 'true') return;
  retry.setAttribute('aria-disabled', 'true');
  $('demo-copy').textContent = '正在连接箱庭…演示操作不会保存到箱庭';
  try {
    await refreshList();
    if (app.mode === 'online') {
      $('spawn-open').focus({ preventScroll: true });
      showToast('已连上加密自留地');
    }
  } finally {
    retry.removeAttribute('aria-disabled');
  }
});

$('spawn-open').addEventListener('click', () => openSpawnDialog('', { useUrlAnchor: Boolean(app.urlAnchor) }));
$('anchor-spawn-btn').addEventListener('click', () => openSpawnDialog('', { useUrlAnchor: true }));
$('anchor-dismiss-btn').addEventListener('click', () => { $('anchor-banner').hidden = true; });
$('spawn-anchor-clear').addEventListener('click', () => {
  spawnState.anchor = null;
  syncSpawnFormUi();
});

document.querySelectorAll('[data-add-days]').forEach((btn) => {
  btn.addEventListener('click', () => {
    $('spawn-expires').value = addDaysIso(app.today, Number(btn.dataset.addDays || 7));
  });
});

document.querySelectorAll('[data-close-dialog]').forEach((btn) => {
  btn.addEventListener('click', () => {
    $(btn.dataset.closeDialog)?.close();
  });
});

document.querySelectorAll('dialog.ep-dialog').forEach((dlg) => {
  dlg.addEventListener('click', (ev) => {
    if (ev.target === dlg) dlg.close();
  });
});

$('evolve-btn').addEventListener('click', openEvolveDialog);
$('revert-btn').addEventListener('click', handleRevert);
$('fold-btn').addEventListener('click', openFoldDialog);
$('expired-fold-btn').addEventListener('click', openFoldDialog);
$('reopen-btn').addEventListener('click', openReopenDialog);

$('talk-copy').addEventListener('click', async () => {
  const txt = $('talk-text').textContent || '';
  if (!txt) return;
  try {
    await navigator.clipboard.writeText(txt);
    showToast('已复制到剪贴板');
  } catch {
    showToast('复制未成功，可手动选中文字');
  }
});
$('talk-close').addEventListener('click', () => { $('talk-bar').hidden = true; });

// ---- 启动 ----
applyAppearance(loadAppearance(), { persist: false });
parseUrlContext();
refreshList();
