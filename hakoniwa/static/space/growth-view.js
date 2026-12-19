// 成长页（2026-11-23 阶段 2 + 2026-11-26 全模块自进化合一）：
// 展示你关心的几个数、你点过的反馈、箱庭自主进化记录（支持一键撤回）与待打磨体验信号。
import { el, api, toast, confirmDialog } from '../lib.js';
import { PAGE_LABEL } from './recent-change.js';

const VERSION = new URL(import.meta.url).search || '';
let insightsBundle = null;
function loadProfileInsightsBundle() {
  insightsBundle ||= import(`/static/agent-ui/profile-insights.js${VERSION}`).catch((err) => {
    insightsBundle = null;
    throw err;
  });
  return insightsBundle;
}

const MODULE_LABEL = { ...PAGE_LABEL, chat: '对话', space: '空间', cellar: '底册', backend: '后台' };
const moduleName = (mod) => MODULE_LABEL[mod] || mod || '空间';

const when = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }); };
const pct = (r) => `${Math.round(r * 100)}%`;
const h2 = (text) => el('h2', { class: 'sp-growth-h' }, text);

function outcomesBlock(d) {
  return [
    el('p', { class: 'sp-growth-fainter' }, `${when(d.sampled_at)} 的数`),
    h2('你关心的几个数'),
    el('div', { class: 'sp-growth-outs' }, (d.outcomes || []).map((o) => {
      const reached = o.goals && o.ratio != null && o.ratio >= o.goals[0];
      const val = o.d ? `${o.n} / ${o.d}` : (o.d === 0 ? '—' : `${o.n}`);
      const sub = [o.d === 0 ? '还没有样本' : '', o.note].filter(Boolean).join('。');
      return el('div', {},
        el('p', { class: 'sp-growth-out-name' }, `${o.name} · ${o.window}`),
        el('p', { class: `sp-growth-out-val num${reached ? ' is-good' : ''}` }, val, o.ratio != null ? el('small', {}, pct(o.ratio)) : null),
        sub ? el('p', { class: 'sp-growth-fainter' }, sub) : null);
    })),
  ];
}

function evolutionsBlock(d, { refresh, onAskNijika } = {}) {
  const list = d.evolutions || [];
  if (!list.length) return [];
  return [
    h2('箱庭近期自主进化'),
    el('div', { class: 'sp-growth-rows' }, list.map((ev) => {
      const revertBtn = ev.can_revert ? el('button', {
        type: 'button',
        class: 'sp-growth-act is-warn',
        onclick: async () => {
          const ok = await confirmDialog(`撤回「${ev.title}」？`, {
            detail: '将经统一发布通道撤回该次改动并恢复上一版线上代码。',
            confirm: '撤回这版',
            destructive: true,
          });
          if (!ok) return;
          revertBtn.disabled = true;
          try {
            await api(`/api/dev/deliverables/${ev.id}/revert`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ reason: '成长页手动撤回' }),
            });
            toast('已提交撤回，正在恢复线上版本');
            void refresh?.();
          } catch (err) {
            revertBtn.disabled = false;
            toast(err?.message || '撤回没成功', 'error');
          }
        },
      }, '撤回这版') : null;
      const askBtn = onAskNijika ? el('button', {
        type: 'button',
        class: 'sp-growth-act',
        onclick: () => onAskNijika({
          area: '成长 · 自主进化',
          title: ev.title,
          prompt: `关于交付 #${ev.id}「${ev.title}」（${ev.project}${ev.sha ? ` · ${ev.sha}` : ''}），我想继续调整：`,
          focusInput: true,
        }),
      }, '继续打磨') : null;
      return el('div', { class: 'sp-growth-evo-row' },
        el('p', { class: 'sp-growth-evo-head' },
          el('span', { class: `sp-growth-word${ev.state === 'deployed' ? ' is-got' : ''}` }, ev.state_label || ev.state),
          el('strong', { class: 'sp-growth-evo-title' }, `${ev.project} · ${ev.title}`),
          ev.sha ? el('span', { class: 'sp-growth-fainter num' }, ev.sha) : null,
          el('span', { class: 'sp-growth-fainter num' }, when(ev.at)),
          revertBtn,
          askBtn,
        ),
        ev.summary ? el('p', { class: 'sp-growth-said' }, ev.summary) : null,
      );
    })),
  ];
}

function frictionBlock(d, { refresh, onAskNijika } = {}) {
  const raw = d.friction_open;
  if (raw && !Array.isArray(raw) && raw.unavailable) {
    return [h2('待打磨的体验信号'), el('p', { class: 'sp-growth-faint' }, `暂时读不到：${raw.unavailable}`)];
  }
  const items = Array.isArray(raw) ? raw : [];
  if (!items.length) return [];
  return [
    h2('待打磨的体验信号'),
    el('div', { class: 'sp-growth-rows' }, items.map((f) => {
      const modLabel = moduleName(f.module);
      const fixBtn = onAskNijika ? el('button', {
        type: 'button',
        class: 'sp-growth-act is-primary',
        onclick: () => onAskNijika({
          area: `体验改进 · ${modLabel}`,
          title: f.summary.slice(0, 36),
          prompt: `请针对这条体验信号直接派工坊或动手改进（改进池 #${f.id}，模块 ${modLabel}）：${f.summary}`,
          focusInput: true,
        }),
      }, '让小夏改') : null;
      const dismissBtn = el('button', {
        type: 'button',
        class: 'sp-growth-act',
        onclick: async () => {
          dismissBtn.disabled = true;
          try {
            await api(`/api/growth/friction/${f.id}/dismiss`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({}),
            });
            void refresh?.();
          } catch (err) {
            dismissBtn.disabled = false;
            toast(err?.message || '没收起成', 'error');
          }
        },
      }, '忽略');
      return el('div', { class: 'sp-growth-evo-row' },
        el('p', { class: 'sp-growth-evo-head' },
          el('span', { class: 'sp-growth-word' }, f.kind_label || '体验信号'),
          el('span', { class: 'sp-growth-fainter num' }, `${modLabel}${f.hits > 1 ? ` · 出现 ${f.hits} 次` : ''} · ${when(f.at)}`),
          fixBtn,
          dismissBtn,
        ),
        el('p', {}, f.summary),
      );
    })),
  ];
}

function marksBlock(d) {
  const marks = d.marks?.recent || [];
  const hours = d.marks?.answer_hours || 48;
  return [h2('你点过的反馈'), marks.length ? el('div', { class: 'sp-growth-rows' }, marks.map((m) => el('div', {},
    el('p', {}, el('span', { class: `sp-growth-word${m.his_mark === 'got' ? ' is-got' : ''}` }, m.label), el('span', { class: 'sp-growth-fainter num' }, when(m.at))),
    el('p', { class: 'sp-growth-said' }, m.i_said || '（这句读不出来）'),
    m.better_reply ? el('p', { class: 'sp-growth-answer' }, el('span', { class: 'sp-growth-fainter' }, '示范接法　'), m.better_reply) : null,
    m.answer != null ? el('p', { class: 'sp-growth-answer' }, el('span', { class: 'sp-growth-fainter' }, '她的说法　'), m.answer || '（她没写）')
      : m.waiting_hours != null ? el('p', { class: `sp-growth-waiting${m.waiting_hours >= hours ? ' is-late' : ''}` },
        m.waiting_hours >= hours ? `超过 ${hours} 小时还没给说法` : `还没处理，已经 ${m.waiting_hours} 小时（她回看时写）`) : null)))
    : el('p', { class: 'sp-growth-faint' }, '还没点过。在对话里她说的每句话下面有「懂我」「没懂」「别发这种」。')];
}

export const GROWTH_BLOCKS = [outcomesBlock, evolutionsBlock, frictionBlock, marksBlock];

export function createGrowthView({ blocks = GROWTH_BLOCKS, onAskNijika = null, onPresenceChange = null } = {}) {
  const heading = el('h1', { class: 'sp-growth-title', tabindex: '-1' }, '小夏的成长');
  const message = el('p', { class: 'sp-growth-faint', role: 'status' }, '正在取…');
  const retry = el('button', { type: 'button', class: 'sp-growth-act', onclick: () => void refresh() }, '重试读取');
  const retryWrap = el('span', { hidden: true }, retry);
  const feedback = el('div', { class: 'sp-growth-evo-head' }, message, retryWrap);
  const records = el('div');
  // Step 6.2：React 19 渐进式挂点（分层画像 Core Profile + 主动性度量），按需展开加载、离开严格 unmount
  let insightsApp = null;
  let insightsOpenTab = null;
  let insightsBootSeq = 0;
  const insightsHost = el('div', { class: 'sp-pi-host', hidden: true });
  const insightsFallback = el('p', { class: 'sp-growth-faint', hidden: true });
  const profileToggleBtn = el('button', {
    type: 'button',
    class: 'sp-growth-act',
    'aria-expanded': 'false',
    'data-pi-toggle': 'profile',
  }, '分层画像');
  const proactivityToggleBtn = el('button', {
    type: 'button',
    class: 'sp-growth-act',
    'aria-expanded': 'false',
    'data-pi-toggle': 'proactivity',
  }, '主动性度量');
  const syncToggleButtons = () => {
    const isProf = insightsOpenTab === 'profile';
    const isProact = insightsOpenTab === 'proactivity';
    profileToggleBtn.setAttribute('aria-expanded', String(isProf));
    profileToggleBtn.classList.toggle('is-primary', isProf);
    proactivityToggleBtn.setAttribute('aria-expanded', String(isProact));
    proactivityToggleBtn.classList.toggle('is-primary', isProact);
  };
  const unmountInsights = () => {
    insightsBootSeq++;
    insightsOpenTab = null;
    syncToggleButtons();
    if (insightsApp) {
      try { insightsApp.unmount(); } catch { /* ignore */ }
      insightsApp = null;
    }
    insightsHost.replaceChildren();
    insightsHost.hidden = true;
    insightsFallback.textContent = '';
    insightsFallback.hidden = true;
  };
  const openInsightsTab = async (tab) => {
    if (disposed) return;
    if (insightsOpenTab === tab) {
      unmountInsights();
      return;
    }
    insightsOpenTab = tab;
    syncToggleButtons();
    insightsFallback.hidden = true;
    insightsHost.hidden = false;
    if (insightsApp) {
      try { insightsApp.setTab(tab); } catch { /* ignore */ }
      return;
    }
    const mySeq = ++insightsBootSeq;
    insightsHost.replaceChildren(el('p', { class: 'sp-growth-faint' }, '正在加载模块…'));
    try {
      const mod = await loadProfileInsightsBundle();
      if (disposed || mySeq !== insightsBootSeq || !insightsOpenTab) return;
      insightsHost.replaceChildren();
      insightsApp = mod.mountProfileInsights(insightsHost, {
        initialTab: insightsOpenTab,
        toast,
        onTabChange: (nextTab) => {
          insightsOpenTab = nextTab;
          syncToggleButtons();
        },
      });
    } catch {
      if (disposed || mySeq !== insightsBootSeq) return;
      insightsHost.replaceChildren();
      insightsHost.hidden = true;
      insightsFallback.textContent = '分层画像与主动性模块暂时加载失败，不影响上方成长记录。';
      insightsFallback.hidden = false;
    }
  };
  profileToggleBtn.addEventListener('click', () => { void openInsightsTab('profile'); });
  proactivityToggleBtn.addEventListener('click', () => { void openInsightsTab('proactivity'); });
  const whispersHost = el('div', { class: 'sp-growth-whispers-host', hidden: true });
  let whispersView = null;
  let whispersOpen = false;
  const whispersToggleBtn = el('button', {
    type: 'button',
    class: 'sp-growth-act',
    'aria-expanded': 'false',
    onclick: async () => {
      whispersOpen = !whispersOpen;
      whispersToggleBtn.setAttribute('aria-expanded', String(whispersOpen));
      whispersToggleBtn.classList.toggle('is-active', whispersOpen);
      if (!whispersOpen) {
        whispersHost.hidden = true;
        return;
      }
      if (!whispersView) {
        try {
          const mod = await import('./whispers-view.js');
          if (disposed) return;
          whispersView = mod.createWhispersView();
          whispersHost.replaceChildren(whispersView.root);
        } catch {
          if (disposed) return;
          whispersOpen = false;
          whispersToggleBtn.setAttribute('aria-expanded', 'false');
          whispersToggleBtn.classList.remove('is-active');
          toast('暂时打不开悄悄话记录', 'error');
          return;
        }
      }
      if (disposed || !whispersOpen) return;
      whispersHost.hidden = false;
      whispersView.reveal?.();
    },
  }, '她和爱丽丝的悄悄话');
  const insightsShell = el('div', { class: 'sp-pi-shell' },
    h2('画像与主动性'),
    el('div', { class: 'sp-pi-launch-row' },
      profileToggleBtn,
      proactivityToggleBtn,
      whispersToggleBtn,
      el('span', { class: 'sp-growth-fainter' }, '按需展开 · 分层只读隔离与近 7/14/30 天接话率'),
    ),
    insightsFallback,
    insightsHost,
    whispersHost,
  );
  const body = el('div', { class: 'sp-growth-body' }, feedback, records, insightsShell);
  const root = el('section', { class: 'sp-posture sp-growth', 'aria-label': '成长' }, heading, body);
  let seq = 0;
  let disposed = false;
  let pending = false;
  let loadedAt = 0;
  let lastData = null;

  async function refresh({ afterWrite = false } = {}) {
    if (disposed || (pending && !afterWrite)) return;
    const mine = ++seq;
    pending = true;
    if (!retryWrap.hidden) retry.setAttribute('aria-disabled', 'true');
    try {
      const d = await api('/api/growth');
      if (disposed || mine !== seq) return;
      loadedAt = Date.now();
      lastData = d;
      records.replaceChildren(...blocks.flatMap((fn) => fn(d, {
        refresh: () => refresh({ afterWrite: true }), onAskNijika,
      })).filter(Boolean));
      insightsShell.hidden = false;
      if (document.activeElement === retry) heading.focus({ preventScroll: true });
      message.textContent = '';
      retryWrap.hidden = true;
      onPresenceChange?.({ label: '成长' });
    } catch (e) {
      if (disposed || mine !== seq) return;
      const transient = e.status === 0 || e.status === 429 || e.status >= 500;
      if (!afterWrite && lastData && transient) {
        message.textContent = '暂时无法更新，仍显示上次读到的记录。';
      } else {
        if (records.contains(document.activeElement)) heading.focus({ preventScroll: true });
        lastData = null;
        loadedAt = 0;
        records.replaceChildren();
        unmountInsights();
        insightsShell.hidden = true;
        message.textContent = e.status === 401 ? '请登录箱庭后再查看。'
          : e.status === 403 ? '当前无权查看成长记录。' : '暂时读不到成长记录。';
      }
      retryWrap.hidden = false;
    } finally {
      if (mine === seq) {
        pending = false;
        retry.removeAttribute('aria-disabled');
      }
    }
  }

  return {
    root,
    reveal() { if (Date.now() - loadedAt > 30_000) void refresh(); },
    conceal() { unmountInsights(); },
    refresh,
    getTalkContext() {
      const openN = Array.isArray(lastData?.friction_open) ? lastData.friction_open.length : 0;
      const sub = openN ? `${openN} 条待打磨信号` : '小夏的成长与箱庭进化';
      return {
        area: '成长',
        title: sub,
        scope: { area: 'growth', object: openN ? `friction:${openN}` : 'overview' },
      };
    },
    dispose() { disposed = true; unmountInsights(); whispersView?.dispose?.(); },
  };
}
