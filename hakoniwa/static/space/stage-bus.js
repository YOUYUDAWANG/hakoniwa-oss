// 箱庭新空间 · 全域舞台总线（stage-bus.js）
// 统一收口 16 个空间模块的：1) 同看对象上下文（getSceneContext）；2) 深层子态直达（applyDeepToActiveView）；
// 3) SSE / 对话结束后的全模块无感热刷新（refreshLiveViews）；4) 底册命中项原位跳转（openCellarHit）。

import { isFixtureMode } from './space-api.js';

export const COLL_PAGE = {
  calendar_events: 'calendar',
  atelier: 'atelier',
  mail: 'mail',
  mail_messages: 'mail',
  transactions: 'ledger',
  accounts: 'ledger',
  balance_snapshots: 'ledger',
  budgets: 'ledger',
  manual_subscriptions: 'ledger',
  health_metrics: 'rhythm',
  health_records: 'rhythm',
  goals: 'projects',
  goal_steps: 'projects',
  goal_logs: 'projects',
  journal: 'review',
  life_events: 'review',
  growth: 'growth',
  workshop: 'workshop',
};

const STICKY_COLL_LABEL = {
  sanctuary: '自留地',
  calendar_events: '日历',
  atelier: '画桌',
  mail: '邮箱',
  mail_messages: '邮箱',
  transactions: '经济',
  accounts: '经济',
  balance_snapshots: '经济',
  budgets: '经济',
  manual_subscriptions: '经济',
  health_metrics: '身心节律',
  health_records: '身心节律',
  goals: '项目',
  goal_steps: '项目',
  goal_logs: '项目',
  journal: '复盘',
  life_events: '复盘',
  growth: '成长',
  workshop: '工坊',
  song_art: '听歌',
};

const HER_COLL_POSTURE = {
  calendar_events: 'calendar',
  mail: 'mail',
  mail_messages: 'mail',
  health_metrics: 'review',
  health_records: 'review',
  journal: 'review',
  life_events: 'review',
  transactions: 'economy',
  accounts: 'economy',
  balance_snapshots: 'economy',
  budgets: 'economy',
  manual_subscriptions: 'economy',
  goals: 'projects',
  goal_steps: 'projects',
  goal_logs: 'projects',
  growth: 'growth',
  workshop: 'workshop',
};

const HER_PAGE_POSTURE = {
  calendar: 'calendar',
  ledger: 'economy',
  economy: 'economy',
  mercari: 'economy',
  rhythm: 'review',
  review: 'review',
  mail: 'mail',
  desk: 'desk',
  music: 'music',
  gallery: 'gallery',
  cinema: 'cinema',
  projects: 'projects',
  fleet: 'fleet',
  growth: 'growth',
  workshop: 'workshop',
  t3: 'workshop',
};

export function enrichResourceDetail(rawDetail, pageLabels = {}) {
  let detail = rawDetail;
  if (detail?.collection && !(detail.ui && detail.ui.kind === 'page' && detail.ui.page)) {
    const page = COLL_PAGE[detail.collection];
    if (page) {
      const ptr = { kind: 'page', page };
      if (detail.slug) ptr.slug = String(detail.slug);
      if (detail.date) ptr.date = String(detail.date);
      if (detail.thread_id) ptr.thread_id = String(detail.thread_id);
      const wid = Number(detail.work_id || 0);
      if (wid > 0) ptr.work_id = wid;
      detail = { ...detail, ui: ptr };
    }
  }
  const stickyWhere = (detail?.ui?.kind === 'page' && pageLabels[detail.ui.page])
    || STICKY_COLL_LABEL[detail?.collection]
    || (detail?.collection === 'music_lyrics' && detail?.source === 'nijika' ? '听歌' : '');
  const herPlace = HER_COLL_POSTURE[detail?.collection]
    || (detail?.ui?.kind === 'page' ? (HER_PAGE_POSTURE[detail.ui.page] || '') : '');
  return { detail, stickyWhere, herPlace };
}

export function extractDeepExtra(src = {}, want = '') {
  const ui = src?.ui && typeof src.ui === 'object' ? src.ui : src;
  const extra = {};
  if (src?.track || ui?.track) extra.track = String(ui.track || src.track);
  else if (want === 'economy' && (ui?.page === 'mercari' || src?.page === 'mercari')) extra.track = 'partner';
  else if (want === 'economy' && (ui?.page === 'ledger' || src?.page === 'ledger' || src?.collection)) extra.track = 'personal';
  if (src?.lens || ui?.lens) extra.lens = String(ui.lens || src.lens);
  if (src?.tab || ui?.tab) extra.tab = String(ui.tab || src.tab);
  const rawDate = String(ui?.date || src?.date || '').trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(rawDate)) extra.date = rawDate;
  if (want === 'review') {
    const isHealth = src?.collection === 'health_metrics' || src?.collection === 'health_records'
      || ui?.page === 'rhythm' || src?.page === 'rhythm';
    if (isHealth) {
      extra.lens = 'rhythm';
      extra.tab = 'rhythm';
    } else if (!extra.tab && extra.lens === 'rhythm') {
      extra.tab = 'rhythm';
    }
    const sid = Number(ui?.session_id || ui?.sessionId || src?.session_id || src?.sessionId || 0);
    if (sid > 0) extra.sessionId = sid;
  }
  if (want === 'sanctuary') {
    const slug = String(src?.slug || ui?.slug || (ui?.kind === 'creation' ? ui.id : '') || '').trim();
    if (slug) extra.slug = slug;
  }
  if (want === 'workshop') {
    const tid = String(ui?.thread_id || ui?.threadId || src?.thread_id || src?.threadId || '').trim();
    const eid = String(ui?.env_id || ui?.envId || src?.env_id || src?.envId || '').trim();
    const proj = String(ui?.project || src?.project || '').trim();
    if (tid) extra.threadId = tid;
    if (eid) extra.envId = eid;
    if (proj) extra.project = proj;
    if (ui?.overview || src?.overview || (!tid && !proj)) extra.overview = true;
  }
  if (want === 'atelier') {
    const wid = Number(ui?.work_id || ui?.workId || src?.work_id || src?.workId || 0);
    const vid = Number(ui?.version_id || ui?.versionId || src?.version_id || src?.versionId || 0);
    if (wid > 0) extra.workId = wid;
    if (vid > 0) extra.versionId = vid;
  }
  if (want === 'mail') {
    const kind = String(ui?.kind || src?.kind || '').trim();
    const mid = String(ui?.message_id || ui?.messageId || src?.message_id || src?.messageId || '').trim();
    const tk = String(ui?.thread_key || ui?.threadKey || src?.thread_key || src?.threadKey || '').trim();
    const acct = String(ui?.account || src?.account || '').trim();
    const subj = String(ui?.subject || src?.subject || '').trim();
    const draftId = ui?.draft_id ?? ui?.draftId ?? src?.draft_id ?? src?.draftId;
    if (kind) extra.kind = kind;
    if (mid) extra.messageId = mid;
    if (tk) extra.threadKey = tk;
    if (acct) extra.account = acct;
    if (subj) extra.subject = subj;
    if (draftId != null && draftId !== '') extra.draftId = draftId;
    if (ui?.draft && typeof ui.draft === 'object') extra.draft = ui.draft;
  }
  if (want === 'projects') {
    const iid = Number(ui?.item_id || ui?.itemId || src?.item_id || src?.itemId || 0);
    const proj = String(ui?.project || src?.project || '').trim();
    if (iid > 0) extra.itemId = iid;
    if (proj) extra.project = proj;
  }
  if (want === 'cinema') {
    const play = String(ui?.play || src?.play || '').trim();
    const item = String(ui?.item || ui?.item_id || src?.item || src?.item_id || '').trim();
    const bring = String(ui?.bring || src?.bring || '').trim();
    const q = String(ui?.q || src?.q || '').trim();
    if (play) extra.play = play;
    if (item) extra.item = item;
    if (bring) extra.bring = bring;
    if (q) extra.q = q;
  }
  return extra;
}

export function parseSpaceParams(hash = location.hash || '', search = location.search || '') {
  const hashRaw = String(hash || '');
  const hashQuery = hashRaw.includes('?') ? hashRaw.split('?')[1] : '';
  const merged = new URLSearchParams(search || '');
  for (const [k, v] of new URLSearchParams(hashQuery)) {
    merged.set(k, v);
  }
  // 地址路径里的姿态（#/space/music）优先于查询串。查询串里残留的 posture=desk 不能把听歌页拉回台面。
  const subMatch = hashRaw.match(/^#\/space\/([a-z0-9_-]+)/i);
  if (subMatch && !new URLSearchParams(hashQuery).get('posture')) {
    merged.set('posture', subMatch[1].toLowerCase());
  }
  return merged;
}

export function mailDeepFromParams(params) {
  if (!params || typeof params.get !== 'function') return {};
  const mid = params.get('message_id') || params.get('messageId') || '';
  const tk = params.get('thread_key') || params.get('threadKey') || '';
  const acct = params.get('account') || '';
  const draftId = params.get('draft') || params.get('draft_id') || params.get('draftId') || '';
  return {
    ...(mid ? { messageId: mid } : {}),
    ...(tk ? { threadKey: tk } : {}),
    ...(acct ? { account: acct } : {}),
    ...(draftId ? { kind: 'draft', draftId } : {}),
  };
}

export function mailHashQuery(extra = {}) {
  if (!extra?.messageId && !extra?.threadKey && extra?.draftId == null) return '';
  const mp = new URLSearchParams();
  if (extra.draftId != null && extra.draftId !== '') mp.set('draft', String(extra.draftId));
  else if (extra.messageId) mp.set('message_id', String(extra.messageId));
  else if (extra.threadKey) mp.set('thread_key', String(extra.threadKey));
  if (extra.account && extra.account !== 'all') mp.set('account', String(extra.account));
  const qs = mp.toString();
  return qs ? `?${qs}` : '';
}

export function applyDeepToActiveView(want, extra = {}, activePosture = '', views = {}, { recordWorkGoto = false } = {}) {
  if (!want || activePosture !== want) return;
  const fixtureHook = isFixtureMode() || (typeof window !== 'undefined' && window.__hkForceSpaceStream);
  if (want === 'calendar' && extra.date) {
    try {
      views.calendar?.showDate?.(extra.date);
      if (fixtureHook) window.__hkLastHerCalDate = extra.date;
    } catch { /* ignore */ }
  }
  if (want === 'sanctuary' && extra.slug) {
    try {
      const opened = views.sanctuary?.openSlug?.(extra.slug);
      if (opened !== false && fixtureHook) window.__hkLastHerSancSlug = extra.slug;
    } catch { /* ignore */ }
  }
  if (want === 'review' && (extra.date || extra.tab || extra.lens || extra.sessionId)) {
    try {
      const opened = views.review?.reveal?.({
        date: extra.date || '',
        tab: extra.tab || (extra.lens === 'rhythm' ? 'rhythm' : ''),
        sessionId: extra.sessionId || null,
      });
      if (opened !== false && extra.date && fixtureHook) window.__hkLastHerReviewDate = extra.date;
    } catch { /* ignore */ }
  }
  if (want === 'economy' && extra.track) {
    try { views.observatory?.setBoard?.('economy', { track: extra.track }); } catch { /* ignore */ }
  }
  if (want === 'projects' && (extra.itemId || extra.project)) {
    try { views.observatory?.openTarget?.(extra); } catch { /* ignore */ }
  }
  if (want === 'workshop' && (extra.threadId || extra.envId)) {
    try { views.workshop?.openThread?.({ threadId: extra.threadId || '', envId: extra.envId || '' }); } catch { /* ignore */ }
  }
  if (want === 'mail' && (extra.messageId || extra.threadKey || extra.draftId != null)) {
    try {
      if (views.mail?.openTarget) views.mail.openTarget(extra);
      else if (extra.messageId) views.mail?.openMessageById?.(extra.messageId, extra.account || '');
    } catch { /* ignore */ }
  }
  if (want === 'cinema' && (extra.play || extra.item || extra.bring || extra.q)) {
    try { views.cinema?.openTarget?.(extra); } catch { /* ignore */ }
  }
  if (want === 'atelier' && extra.workId > 0) {
    let opened = true;
    try {
      opened = views.atelier?.open?.(extra.workId, extra.versionId > 0 ? { version: extra.versionId } : {});
    } catch { /* ignore */ }
    if (opened !== false) {
      try {
        const h = extra.versionId > 0
          ? `#/space/atelier?work=${extra.workId}&v=${extra.versionId}`
          : `#/space/atelier?work=${extra.workId}`;
        if ((location.hash || '') !== h) {
          history.replaceState({ ...(history.state || {}), hkPosture: 'atelier' }, '', h);
        }
      } catch { /* ignore */ }
      if (recordWorkGoto && fixtureHook) window.__hkLastChatGotoWork = extra.workId;
    }
  }
}

export function resolveSceneContext({ activePosture, postures, musicCurrent, songTalkContext, views = {} }) {
  if (activePosture === 'music') return songTalkContext(musicCurrent);
  const viewMap = {
    workshop: views.workshop,
    mail: views.mail,
    atelier: views.atelier,
    sanctuary: views.sanctuary,
    calendar: views.calendar,
    review: views.review,
    economy: views.observatory,
    projects: views.observatory,
    fleet: views.observatory,
    cinema: views.cinema,
    books: views.books,
    gallery: views.gallery,
    growth: views.growth,
    desk: views.desk,
  };
  const custom = viewMap[activePosture]?.getTalkContext?.(activePosture);
  if (custom && custom.title) return custom;
  const label = postures.find(([id]) => id === activePosture)?.[1] || activePosture;
  return { area: label, title: label, scope: { area: activePosture, object: '' } };
}

export async function refreshLiveViews({
  source = '',
  detail = null,
  collections = null,
  activePosture = '',
  views = {},
  refreshObservatory,
  refreshDeskEverywhere,
  decide,
}) {
  const single = String(detail?.collection || '');
  const colls = collections instanceof Set ? collections : (single ? new Set([single]) : null);
  const isResync = source === 'space_resync' || !colls;
  const match = (...names) => !colls || names.some((n) => colls.has(n));
  if (source === 'chat' || isResync) views.calendar?.refresh?.();
  if (source !== 'review') views.review?.refresh?.();
  if (views.observatory) void refreshObservatory?.();
  if (activePosture === 'desk' && match('desk', 'sanctuary')) {
    void refreshDeskEverywhere?.();
  }
  if (views.mail && match('mail', 'mail_messages')) {
    if (activePosture === 'mail') {
      try { void views.mail.refresh?.(); } catch { /* ignore */ }
    }
  }
  if ((source === 'chat' || isResync) && views.sanctuary && match('sanctuary') && activePosture === 'sanctuary') {
    try { void (views.sanctuary.syncQuiet ? views.sanctuary.syncQuiet() : views.sanctuary.refresh?.()); } catch { /* ignore */ }
  }
  if ((source === 'chat' || isResync) && views.atelier && match('atelier') && activePosture === 'atelier' && !views.atelier.isPainting?.()) {
    try { void views.atelier.refresh?.(); } catch { /* ignore */ }
  }
  if (views.growth && match('growth') && activePosture === 'growth') {
    try { void views.growth.refresh?.(); } catch { /* ignore */ }
  }
  if (views.workshop && match('workshop') && activePosture === 'workshop') {
    try { void views.workshop.refresh?.(); } catch { /* ignore */ }
  }
  if (match('chat') || (match('workshop') && Number(detail?.chat_widgets_settled || 0) > 0)) {
    try { void views.ask?.refresh?.(); } catch { /* ignore */ }
    try { void views.omni?.refreshIfIdle?.(); } catch { /* ignore */ }
  }
  decide?.refresh?.();
}

export function openCellarHit(it, { openTalkThread, switchPosture, openCreation, getViews = null, views: rawViews = {} }) {
  if (!it?.kind) return false;
  const currentViews = () => (typeof getViews === 'function' ? getViews() : rawViews) || {};
  const after = (ready, fn) => {
    const run = () => { try { fn(); } catch { /* ignore */ } };
    if (ready && typeof ready.then === 'function') void ready.then(run);
    else run();
  };
  if (it.kind === 'chat_thread' && Number(it.id) > 0) {
    openTalkThread(Number(it.id));
    return true;
  }
  if (it.kind === 'calendar_event' && /^\d{4}-\d{2}-\d{2}$/.test(it.date || '')) {
    after(switchPosture('calendar', { date: it.date }), () => currentViews().calendar?.showDate?.(it.date));
    return true;
  }
  if (it.kind === 'atelier_work' && Number(it.work_id || it.id) > 0) {
    const wid = Number(it.work_id || it.id);
    after(switchPosture('atelier', { workId: wid }), () => currentViews().atelier?.open?.(wid));
    return true;
  }
  if (it.kind === 'sanctuary_creation' && (it.slug || it.id)) {
    openCreation(String(it.slug || it.id), { force: true });
    return true;
  }
  if (it.kind === 'cinema_item') {
    const q = String(it.title || '').replace(/\s+S\d+$/i, '').trim();
    after(switchPosture('cinema'), () => currentViews().cinema?.focusSearch?.(q));
    return true;
  }
  if (it.kind === 'recording_session' && Number(it.id) > 0) {
    after(
      switchPosture('review', { date: it.date || '', tab: 'audio', sessionId: Number(it.id) }),
      () => currentViews().review?.reveal?.({ date: it.date || '', tab: 'audio', sessionId: Number(it.id) }),
    );
    return true;
  }
  return false;
}
