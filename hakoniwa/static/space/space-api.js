// 箱庭 · 四态光学空间统一数据与反黑话适配层（space-api.js）
// 1. 严守反工程黑话铁律：剥离一切 #编号、SSE、Sealer、Zero-Trust、origin=null、Trajectory 等内部术语。
// 2. 100% 对接真实后端：/api/space/desk, /api/observatory/snapshot, /api/cellar/sheet, /api/cellar/search,
//    /api/space/presence, /api/workshop/*, /api/dev/deliverables/*, /api/sanctuary/creations*, /api/butler*, /api/music*。
// 3. 接口读不到就照实说读不到（返回里带 unavailable），不拿别的接口拼一份看起来像真数的回落（docs/backend-standard.md 规范 1）。

import { api, post, humanizeText } from '../lib.js';
import { handLabel, stateWords, checksWords, reviewWords, nameThen } from '../words.js';
import { buildFixtureCellarSheet } from './space-fixture-cellar.js';
export { nameThen };   // desk-view、抽屉沿用从这里拿   // 编程手的名字、交付状态的说法只有这一张表（从 hakoniwa/words.py 生成）

export function cleanSpaceCopy(raw) {
  if (raw == null) return '';
  return humanizeText(String(raw)).replace(/\s{2,}/g, ' ').trim();
}

/** 把接口给的 ISO 时间（2026-11-12T02:02:00+00:00）写成东京时间的「11月12日 11:02」；今天的只写时刻。认不出就原样返回。 */
export function formatWhen(raw) {
  const s = String(raw ?? '').trim();
  if (!/^\d{4}-\d{2}-\d{2}T/.test(s)) return s;
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  const parts = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Tokyo', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(d).map((p) => [p.type, p.value]));
  const today = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Tokyo', year: 'numeric', month: 'numeric', day: 'numeric',
  }).formatToParts(new Date()).map((p) => [p.type, p.value]));
  const clock = `${parts.hour}:${parts.minute}`;
  if (parts.year === today.year && parts.month === today.month && parts.day === today.day) return `今天 ${clock}`;
  const md = `${parts.month}月${parts.day}日 ${clock}`;
  return parts.year === today.year ? md : `${parts.year}年${md}`;
}

export function formatYen(val, { signed = false } = {}) {
  const n = Math.round(Number(val) || 0);
  const abs = Math.abs(n).toLocaleString('ja-JP');
  if (signed && n > 0) return `+¥${abs}`;
  if (n < 0) return `-¥${abs}`;
  return `¥${abs}`;
}

/** 空值不是 0。null、缺省、空串都不是金额；0 和负数是给出的有限数。 */
export function presentFinite(value) {
  if (value == null || typeof value === 'boolean') return null;
  if (typeof value === 'string' && value.trim() === '') return null;
  if (typeof value === 'object') return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

const MONEY_ORDER = ['JPY', 'CNY', 'TRY', 'USD', 'EUR', 'HKD'];
const MONEY_NAMES = {
  JPY: '日元',
  CNY: '人民币',
  TRY: '里拉',
  USD: '美元',
  EUR: '欧元',
  HKD: '港币',
};

function readMoneyBag(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out = {};
  for (const [k, v] of Object.entries(raw)) {
    const cur = String(k || '').toUpperCase();
    const n = presentFinite(v);
    if (!cur || n == null || n === 0) continue;
    out[cur] = n;
  }
  return out;
}

function normalizeLedgerFx(raw) {
  const fx = raw && typeof raw === 'object' ? raw : {};
  const loading = Boolean(fx.loading) || fx.state === 'loading';
  return {
    ok: Boolean(fx.ok),
    needed: Boolean(fx.needed),
    loading,
    state: loading ? 'loading' : (fx.state || ''),
    stale: Boolean(fx.stale),
    note: cleanSpaceCopy(fx.note || ''),
    sourceLabel: cleanSpaceCopy(fx.source_label || fx.sourceLabel || ''),
    fetchedLabel: cleanSpaceCopy(fx.fetched_label || fx.fetchedLabel || ''),
    fetchedAt: fx.fetched_at || fx.fetchedAt || null,
  };
}

function moneyBagOrLegacy(raw, legacy, legacyCurrency) {
  const bag = readMoneyBag(raw);
  if (Object.keys(bag).length) return bag;
  const n = presentFinite(legacy);
  if (n == null) return { JPY: 0 };
  if (n === 0) return { JPY: 0 };
  const cur = String(legacyCurrency || 'JPY').toUpperCase() || 'JPY';
  return { [cur]: n };
}

function soleMoneyCode(bag) {
  const keys = Object.keys(bag || {}).filter((k) => Number(bag[k]) !== 0);
  return keys.length === 1 ? keys[0] : '';
}

function plainAmount(value, currency) {
  const n = Number(value) || 0;
  const rounded = Math.round(n * 100) / 100;
  const absNum = Math.abs(rounded);
  const digits = currency === 'JPY' && Number.isInteger(absNum) ? 0 : 2;
  const abs = absNum.toLocaleString('ja-JP', { minimumFractionDigits: 0, maximumFractionDigits: digits });
  return rounded < 0 ? `-${abs}` : abs;
}

/** 只有日元时仍是 ¥69,844。两种及以上分行，例如「69,844 日元」和「298 人民币」。不换算。 */
export function formatMoneyLines(bag, { empty = '¥0' } = {}) {
  const entries = Object.entries(bag || {})
    .map(([c, v]) => [String(c || '').toUpperCase(), presentFinite(v)])
    .filter(([c, v]) => c && v != null && v !== 0);
  entries.sort((a, b) => {
    const ia = MONEY_ORDER.indexOf(a[0]);
    const ib = MONEY_ORDER.indexOf(b[0]);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a[0].localeCompare(b[0]);
  });
  if (!entries.length) return empty;
  if (entries.length === 1 && entries[0][0] === 'JPY') return formatYen(entries[0][1]);
  return entries.map(([c, v]) => `${plainAmount(v, c)} ${MONEY_NAMES[c] || c}`).join('\n');
}

export function formatLedgerAmount(amount, currency = 'JPY', { signed = false } = {}) {
  if (typeof amount === 'string' && amount.trim() && !Number.isFinite(Number(amount))) return amount;
  const n = Number(amount);
  if (!Number.isFinite(n)) return '';
  const cur = String(currency || 'JPY').toUpperCase();
  if (cur === 'JPY') return formatYen(n, { signed });
  const text = formatMoneyLines({ [cur]: Math.abs(n) });
  if (n < 0) return `-${text}`;
  if (signed && n > 0) return `+${text}`;
  return text;
}

export function isFixtureMode() {
  try {
    const q = new URLSearchParams(location.search || location.hash.split('?')[1] || '');
    return q.get('fixture') === '1';
  } catch {
    return false;
  }
}

const PROJECT_LABELS = {
  hakoniwa: '箱庭',
  nenrin: '年轮',
  mercari: '煤炉管家',
};

export function handDisplayName(hand) {
  return handLabel(hand) || '编程手';
}

function projectDisplayName(proj) {
  const raw = String(proj || '').trim();
  return PROJECT_LABELS[raw.toLowerCase()] || cleanSpaceCopy(raw) || '箱庭';
}

function normalizeScreenshots(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((s, idx) => {
      if (typeof s === 'string' && s.trim()) {
        return { label: `画面 ${idx + 1}`, url: s.trim() };
      }
      if (s && typeof s === 'object') {
        const url = String(s.url || s.src || s.data_url || '').trim();
        if (!url) return null;
        return { label: cleanSpaceCopy(s.label || s.stage || `画面 ${idx + 1}`) || `画面 ${idx + 1}`, url };
      }
      return null;
    })
    .filter(Boolean);
}

function normalizeWorkshopItem(w = {}, { defaultAwaiting = false } = {}) {
  const delivId = w.deliverable_id || w.id || null;
  const touchesUi = w.touches_ui !== false;
  const state = String(w.state ?? '').trim();
  const hasExplicitShort = w.state_short !== undefined || w.status_short !== undefined;
  const hasExplicitWords = w.state_words !== undefined || w.status_label !== undefined || w.state_label !== undefined;
  const rawShort = cleanSpaceCopy(w.state_short ?? w.status_short ?? '');
  const rawWords = cleanSpaceCopy(w.state_words ?? w.status_label ?? w.state_label ?? '');
  return {
    id: w.id || w.deliverable_id || w.item_id,
    deliverableId: delivId,
    itemId: w.item_id || null,
    project: projectDisplayName(w.project),
    title: cleanSpaceCopy(w.title || '分支优化已就绪'),
    taskTitle: cleanSpaceCopy(w.task_title || ''),      // 当初派给它的那件事（人话）；它自己起的标题常常看不懂
    // 状态的说法优先用接口给的；接口没给（直接从交付列表来的条目）就查同一张表，没有状态就留空，不新造状态
    stateWords: hasExplicitWords ? rawWords : stateWords(state).label,   // 现在到哪一步、要不要你点头
    stateShort: hasExplicitShort ? rawShort : stateWords(state).short,
    stateFact: cleanSpaceCopy(w.state_fact ?? stateWords(state).fact),      // 接在事实后面的半句（不重复徽标上的话）
    awaiting: w.awaiting != null ? Boolean(w.awaiting) : (state ? stateWords(state).awaiting : defaultAwaiting),   // 是不是在等你定：上线、重改或不要
    whyWaiting: cleanSpaceCopy(w.why_waiting || ''),     // 为什么停着没自己上线（冲突、敏感、没上成……）
    nijikaNote: cleanSpaceCopy(w.nijika_note || ''),    // 助手摆这张卡时自己写的那句话
    filesCount: Number(w.files_count ?? (Array.isArray(w.files_changed) ? w.files_changed.length : 0)),
    reviewed: Boolean(w.reviewed),
    // 照着逐行改动写的两三句人话（原来怎样、现在怎样）；没有就是空数组
    changeNotes: {
      changed: (Array.isArray(w.change_notes?.changed) ? w.change_notes.changed : []).map((t) => cleanSpaceCopy(t)).filter(Boolean),
      notice: cleanSpaceCopy(w.change_notes?.notice || ''),
    },
    hasDiff: Boolean(w.has_diff),
    // 复查、检查的说法优先用接口给的；没给就查同一张表
    reviewWords: cleanSpaceCopy(w.review_words || '') || reviewWords(w.review_verdict, w.reviewer_hand)[0],
    reviewerLabel: cleanSpaceCopy(w.reviewer_label || ''),
    checksText: (Number(w.test_passed ?? 0) || Number(w.test_failed ?? 0)) ? checksWords(w.test_passed, w.test_failed) : '',
    summary: cleanSpaceCopy(w.summary || ''),
    coderHand: cleanSpaceCopy(w.coder_label || '') || handDisplayName(w.coder_hand || w.hand),
    state,
    stateLabel: hasExplicitWords ? rawWords : stateWords(state).label,
    touchesUi,
    testPassed: Number(w.test_passed ?? 0),
    testFailed: Number(w.test_failed ?? 0),
    gateProblems: (Array.isArray(w.gate_problems) ? w.gate_problems : []).map((t) => cleanSpaceCopy(t)).filter(Boolean),
    gateBrief: (w.gate_brief && typeof w.gate_brief === 'object' && w.gate_brief.did)
      ? {
          did: cleanSpaceCopy(w.gate_brief.did || ''),
          why: cleanSpaceCopy(w.gate_brief.why || ''),
          ask: cleanSpaceCopy(w.gate_brief.ask || ''),
          action: String(w.gate_brief.action || ''),
        }
      : null,
    previewUrl: w.preview_url || (touchesUi && delivId ? `/api/workshop/preview/${delivId}/` : ''),
    branch: w.branch || '',
    diffStat: humanizeDiffStat(w.diff_stat || ''),
    filesChanged: Array.isArray(w.files_changed) ? w.files_changed : [],
    screenshots: normalizeScreenshots(w.screenshots),
  };
}

// ============================================================================
// 1. 当下台面（Living Desk）加载与归一化
// ============================================================================
export async function fetchDeskState() {
  if (isFixtureMode()) return normalizeDesk(FIXTURE_DESK);
  try {
    const raw = await api('/api/space/desk');
    return normalizeDesk(raw);
  } catch {
    // 读不到就是读不到：页面写「台面读不到，稍后再试」。
    // 2026-11-15 前这里拿 /api/today 拼一份回落，读的字段名不对（waiting_today，接口给的是 waiting），
    // 结果恒为空：回落出来的是一张「台面是空的 · 现在没有等你定的事」的占位卡，页面画成空台面。
    return { ...normalizeDesk({}), unavailable: true };
  }
}

export function normalizeDesk(raw = {}) {
  const m = raw.manifest || raw.desk || raw || {};
  const compassRaw = m.lead_compass || m.compass || m.primary || null;
  const leadCompass = compassRaw ? {
    id: compassRaw.id || 'lead-1',
    kicker: cleanSpaceCopy(compassRaw.kicker || compassRaw.tag || ''),   // 小标由她自己起；没写就不显示（原来固定写「眼下最顺手的一步」）
    title: cleanSpaceCopy(compassRaw.title || compassRaw.headline || ''),
    whyNow: cleanSpaceCopy(compassRaw.why_now || compassRaw.reason || compassRaw.summary || ''),
    // 程序兜底时后端会给 half_step_title（「已经做了的」）；只有助手摆的台面才叫「她先铺好的半步」
    halfStepTitle: cleanSpaceCopy(compassRaw.half_step_title ?? ''),
    halfStep: cleanSpaceCopy(compassRaw.half_step || compassRaw.stepping_stone || compassRaw.draft || ''),
    nextLabel: cleanSpaceCopy(compassRaw.next_label || compassRaw.action_label || '顺着底稿往下推进'),
    dossierSlug: compassRaw.dossier_slug || compassRaw.slug || '',
    actionPayload: compassRaw.action_payload || null,
    evidenceRefs: normalizeRefs(compassRaw.evidence_refs || compassRaw.refs),
  } : null;

  const cardsRaw = Array.isArray(m.curated_cards) ? m.curated_cards : (Array.isArray(m.cards) ? m.cards : []);
  const curatedCards = cardsRaw.slice(0, 3).map((c, idx) => ({
    id: c.id || `card-${idx}`,
    kind: c.kind || 'curated',
    badge: cleanSpaceCopy(c.badge || kindBadge(c.kind)),
    title: cleanSpaceCopy(c.title || ''),
    summary: cleanSpaceCopy(c.summary || c.body || c.detail || ''),
    actionLabel: cleanSpaceCopy(c.action_label || c.cta || '查看并处理'),
    secondaryLabel: cleanSpaceCopy(c.secondary_label || ''),
    deliverableId: c.deliverable_id || c.action_payload?.deliverable_id || null,
    itemId: c.item_id || c.action_payload?.item_id || null,
    actionPayload: c.action_payload || c,
    evidenceRefs: normalizeRefs(c.evidence_refs || c.refs),
  }));

  const wsRaw = m.workshop_strip || m.workshop || raw.workshop || {};
  const wsItemsRaw = Array.isArray(wsRaw.items) ? wsRaw.items : (Array.isArray(wsRaw) ? wsRaw : []);
  const workshopItems = wsItemsRaw.map((w) => normalizeWorkshopItem(w));
  const awaitingRaw = Array.isArray(raw.awaiting_handoffs) ? raw.awaiting_handoffs : null;
  const awaitingHandoffs = awaitingRaw
    ? awaitingRaw.map((w) => normalizeWorkshopItem(w, { defaultAwaiting: true })).filter((w) => w.awaiting)
    : workshopItems.filter((w) => w.awaiting);

  const peekRaw = m.sanctuary_peek || raw.sanctuary_peek || null;
  const sanctuaryPeek = peekRaw && (peekRaw.title || peekRaw.unseen_count) ? {
    id: peekRaw.id || peekRaw.slug || 'peek',
    slug: peekRaw.slug || '',
    title: cleanSpaceCopy(peekRaw.title || '自留地有新玩意'),
    words: cleanSpaceCopy(peekRaw.nijika_words || peekRaw.words || ''),
    unseenCount: Number(peekRaw.unseen_count ?? (peekRaw.seen_at ? 0 : 1)),
  } : null;

  const swRaw = m.shield_whisper || raw.shield_whisper || {};
  const shieldText = typeof swRaw === 'string'
    ? cleanSpaceCopy(swRaw)
    : cleanSpaceCopy(swRaw.text || buildShieldLine(swRaw));

  return {
    version: Number(raw.version || 1),
    canRollback: Boolean(raw.can_rollback ?? (Number(raw.version || 1) > 1)),
    mode: raw.mode || m.mode || 'flow',
    cartridge: raw.cartridge || raw.active_cartridge || '',
    reasonNote: cleanSpaceCopy(raw.reason_note || m.reason_note || ''),
    // 台面是谁摆的：'nijika'（她）、'owner'（你自己）、'system'（还没人摆，程序先放的）
    curatedBy: ['nijika', 'owner'].includes(raw.curated_by || raw.actor) ? (raw.curated_by || raw.actor) : 'system',
    updatedAt: raw.updated_at || null,
    reasonHidden: Boolean(raw.reason_hidden),   // 最上面那句话他点了收起
    cleared: Boolean(raw.cleared),              // 这一版上的卡他都处理了
    leadCompass,
    curatedCards,
    workshopItems,
    awaitingHandoffs,
    sanctuaryPeek,
    shieldWhisper: {
      text: shieldText,   // 没有记录就不显示这一行，不编一句「已静默归档」
      refKind: swRaw?.ref_kind || 'shield',
    },
    cartridges: Array.isArray(raw.cartridges) ? raw.cartridges : null,
  };
}

function kindBadge(kind) {
  const map = {
    scout: '主动试做',
    deliverable: '预览就绪',
    wish: '心愿降价',
    mail_draft: '回信草稿',
    empathy: '替你备好',
    briefing: '整理结论',
  };
  return map[kind] || '智能整理';
}

function humanizeDiffStat(raw = '') {
  const s = String(raw || '').trim();
  if (!s) return '';
  const m = s.match(/(\d+)\s+files?\s+changed(?:,\s*\+?(\d+))?(?:\s*-(\d+))?/i);
  if (m) {
    const files = m[1];
    const add = m[2] ? `+${m[2]}` : '';
    const del = m[3] ? `-${m[3]}` : '';
    const delta = [add, del].filter(Boolean).join(' / ');
    return delta ? `改动 ${files} 处文件（${delta}）` : `改动 ${files} 处文件`;
  }
  return cleanSpaceCopy(s);
}

function buildShieldLine(sw = {}) {
  const parts = [];
  if (Number(sw.muted_count) > 0) parts.push(`已静默挡下 ${sw.muted_count} 条打扰`);
  if (Number(sw.auto_ledger_count) > 0) parts.push(`自动归档 ${sw.auto_ledger_count} 笔账单`);
  else if (Number(sw.auto_fixed_count) > 0) parts.push(`顺手修好 ${sw.auto_fixed_count} 处小问题`);
  return parts.join(' · ');
}

function normalizeRefs(refs) {
  if (!Array.isArray(refs)) return [];
  return refs.slice(0, 4).map((r) => ({
    kind: r.kind || 'record',
    id: r.id ?? r.ref ?? '',
    label: cleanSpaceCopy(r.label || r.title || refKindLabel(r.kind)),
  }));
}

function refKindLabel(kind) {
  const map = {
    mail: '查看原信',
    transaction: '核对账目',
    personal_finance: '个人账明细',
    book_daigou: '代购明细',
    book_partner: '合伙卡牌明细',
    book_own: '自营生意明细',
    subscription: '固定订阅',
    company_finance: '公司账明细',
    mercari: '煤炉单据',
    person: '往来档案',
    deliverable: '改动详情',
    project: '项目脉络',
    machine: '机器清单',
    goal: '目标脉络',
    shield: '静音记录',
    chat_thread: '对话',
    calendar_event: '日程',
    journal: '日记',
    life_event: '经历',
    decision: '决定',
  };
  return map[kind] || '核对原件';
}

// 他在台面上点了「做完了」（done）或「收起」（hide）
export async function markDeskCard(cardId, verdict) {
  return normalizeDesk(await post('/api/space/desk/mark', { card_id: cardId, verdict }));
}

export async function rollbackDeskState() {
  return post('/api/space/desk/rollback', {});
}

/** 换布景卡带、锁定或解锁。没存上就返回 ok: false，调用处提示没存上（原来失败也返回成功）。 */
export async function updateStageCartridge(op, cartridgeId) {
  if (isFixtureMode()) return { ok: true, cartridge_id: cartridgeId };   // 演示数据没有后端可存
  try {
    const res = await post('/api/space/stage', { op, cartridge_id: cartridgeId });
    return { ...res, ok: res?.ok !== false };
  } catch (err) {
    return { ok: false, cartridge_id: cartridgeId, detail: err?.message || '' };
  }
}

// ============================================================================
// 2. 全景视界（Observatory）加载与归一化（严格双轨隔离：personal vs mercari）
// ============================================================================
export async function fetchObservatorySnapshot() {
  if (isFixtureMode()) return normalizeObservatory(FIXTURE_OBSERVATORY);
  try {
    const raw = await api('/api/observatory/snapshot');
    return normalizeObservatory(raw);
  } catch {
    // 读不到：各看板写一行「读不到」，不画 ¥0 和空列表。
    // 2026-11-15 前这里拿 /api/resources、/api/quotas 拼回落，读的字段名不对（devices / quotas，接口给的是 machines / items），
    // 结果机器和额度为空、财务显示 ¥0，没有任何提示。
    return { unavailable: true, generatedAt: null };
  }
}

export function normalizeObservatory(raw = {}) {
  const pf = raw.personal_finance || raw.personal || {};
  const cf = raw.company_finance || raw.company || {};
  const mc = raw.mercari_studio || raw.mercari || {};
  const rt = raw.rhythm_telemetry || raw.rhythm || {};
  const pm = Array.isArray(raw.projects_momentum) ? raw.projects_momentum : (Array.isArray(raw.projects) ? raw.projects : []);
  const ft = raw.fleet_telemetry || raw.fleet || {};

  const fmtShortDate = (rawD) => String(rawD || '').slice(-5).replace('-', '/');
  const stripDatePrefix = (lbl) => cleanSpaceCopy(lbl).replace(/^\d{1,2}[/-]\d{1,2}\s*[·•]\s*/, '');

  const mapOwnerSeries = (block, kind) => {
    const fallbackCur = (block.month_spent_in_jpy === false && block.currency)
      ? String(block.currency).toUpperCase()
      : 'JPY';
    return (Array.isArray(block.daily_series) ? block.daily_series : (Array.isArray(block.series) ? block.series : [])).map((d) => {
      const amount = Number(d.amount ?? d.spent ?? d.value ?? 0);
      const amounts = readMoneyBag(d.amounts);
      return {
        date: fmtShortDate(d.date || d.day),
        fullDate: d.date || d.day || '',
        amount: Number.isFinite(amount) ? amount : 0,
        amounts: Object.keys(amounts).length ? amounts : (amount ? { [fallbackCur]: amount } : {}),
        label: stripDatePrefix(d.label || d.note || ''),
        ref: d.ref || { kind, id: d.date || d.day || 'day' },
      };
    });
  };
  const mapOwnerCategories = (block, kind) => (Array.isArray(block.categories) ? block.categories : []).map((c) => {
    const rawRatio = Number(c.ratio ?? c.pct ?? 0);
    const pct = rawRatio > 0 && rawRatio <= 1 ? Math.round(rawRatio * 100) : Math.round(rawRatio);
    return {
      name: cleanSpaceCopy(c.name || c.category || '其他日常'),
      amount: Number(c.amount ?? c.spent ?? 0),
      currency: String(c.currency || 'JPY').toUpperCase(),
      ratio: pct,
      ref: c.ref || { kind, id: c.name || c.category || 'cat' },
    };
  });
  const personalSeries = mapOwnerSeries(pf, 'personal_finance');
  const personalCategories = mapOwnerCategories(pf, 'personal_finance');
  const companySeries = mapOwnerSeries(cf, 'company_finance');
  const companyCategories = mapOwnerCategories(cf, 'company_finance');

  const mercariSeries = (Array.isArray(mc.daily_series) ? mc.daily_series : (Array.isArray(mc.series) ? mc.series : [])).map((d) => ({
    date: fmtShortDate(d.date || d.day),
    fullDate: d.date || d.day || '',
    revenue: Number(d.revenue ?? d.amount ?? d.value ?? 0),
    count: Number(d.count ?? d.orders ?? 0),
    label: stripDatePrefix(d.label || ''),
    ref: d.ref || { kind: 'mercari', id: d.date || d.day || 'batch' },
  }));

  const mercariFunnel = (Array.isArray(mc.funnel) ? mc.funnel : []).map((f) => ({
    stage: f.stage || f.id || '',
    label: cleanSpaceCopy(f.label || f.name || ''),
    count: Number(f.count ?? 0),
    amount: Number(f.amount ?? f.total ?? 0),
    ref: f.ref || { kind: 'mercari', id: f.stage || f.label || 'stage' },
  }));

  const ringsRaw = rt.rings || {};
  const focusRing = ringsRaw.focus || { current: rt.focus_hours ?? 0, target: 5.5, label: '深度创造' };
  const sleepRing = ringsRaw.sleep || { current: rt.sleep_hours ?? 0, target: 7.5, label: '昨夜睡眠', detail: rt.sleep_detail || '' };
  const walkRing = ringsRaw.walk || { current: rt.walk_minutes ?? 0, target: 45, label: '离屏透气' };

  const SPECTRUM_KIND_MAP = {
    deep_code: 'create',
    general: 'create',
    create: 'create',
    reading: 'read',
    read: 'read',
    comms: 'talk',
    talk: 'talk',
    rest: 'rest',
  };

  const hourly = (Array.isArray(rt.hourly_spectrum) ? rt.hourly_spectrum : (Array.isArray(rt.hourly) ? rt.hourly : [])).map((h) => {
    const hr = String(h.hour ?? '').padStart(2, '0');
    const rawLbl = cleanSpaceCopy(h.label || h.summary || '');
    const strippedLbl = rawLbl.includes('enc:v1:') ? '' : rawLbl.replace(/^\d{1,2}:\d{2}\s*[·•]\s*/, '');
    return {
      hour: hr,
      minutes: Number(h.minutes ?? h.active_minutes ?? 0),
      kind: SPECTRUM_KIND_MAP[h.kind] || 'create',
      label: strippedLbl || (Number(h.minutes) > 0 ? `屏幕活跃 ${Math.round(Number(h.minutes))} 分钟` : '没有屏幕活动'),
      future: Boolean(h.future),
      ref: h.ref || { kind: 'rhythm', id: `hour:${hr}` },
    };
  });

  const projects = pm.map((p, idx) => ({
    id: p.id || `proj-${idx}`,
    slug: p.slug || p.id || p.name || `proj-${idx}`,
    name: cleanSpaceCopy(p.name || p.title || '项目'),
    milestone: cleanSpaceCopy(p.milestone || p.summary || p.next_step || ''),
    progressPct: p.progress_pct != null ? Math.max(0, Math.min(100, Math.round(Number(p.progress_pct)))) : null,
    activeDays: Number(p.active_days_7d ?? p.active_days ?? 0),
    deliverables7d: Number(p.deliverables_7d ?? 0),
    awaitingCount: Number(p.awaiting_count ?? 0), openCount: Number(p.open_count ?? 0),
    openFailuresCount: Number(p.open_failures_count ?? 0), openNextCount: Number(p.open_next_count ?? 0), recentArcsCount: Number(p.recent_arcs_count ?? 0),
    series: Array.isArray(p.series) ? p.series.map((v) => Math.max(0, Number(v) || 0)) : [],
    statusLabel: cleanSpaceCopy(p.status_label || '在推进'),
    activityLabel: cleanSpaceCopy(p.activity_label || ''),
    updatedAt: p.updated_at || null,
    ref: p.ref || { kind: 'project', id: p.slug || p.id || p.name },
  }));

  const normSample = (s) => (s && typeof s === 'object' ? {
    at: s.at || '',
    hm: s.hm || '',
    cpuPct: s.cpu_pct != null ? Number(s.cpu_pct) : null,
    memPct: s.mem_pct != null ? Number(s.mem_pct) : null,
    memUsedGb: s.mem_used_gb != null ? Number(s.mem_used_gb) : null,
    memTotalGb: s.mem_total_gb != null ? Number(s.mem_total_gb) : null,
    gpuPct: s.gpu_pct != null ? Number(s.gpu_pct) : null,
    vramPct: s.vram_pct != null ? Number(s.vram_pct) : null,
    vramUsedGb: s.vram_used_gb != null ? Number(s.vram_used_gb) : null,
    vramTotalGb: s.vram_total_gb != null ? Number(s.vram_total_gb) : null,
    gpuTempC: s.gpu_temp_c != null ? Number(s.gpu_temp_c) : null,
    diskPct: s.disk_pct != null ? Number(s.disk_pct) : null,
    load1m: s.load_1m != null ? Number(s.load_1m) : null,
  } : null);

  const nodes = (Array.isArray(ft.nodes) ? ft.nodes : []).map((n) => {
    const samples = (Array.isArray(n.samples) ? n.samples : []).map(normSample).filter(Boolean);
    const latest = normSample(n.latest) || (samples.length ? samples[samples.length - 1] : null);
    return {
      id: n.id || n.name,
      sampleKey: n.sample_key || n.id || n.name,
      name: cleanSpaceCopy(n.name || ''),
      role: cleanSpaceCopy(n.role || ''),
      specSummary: cleanSpaceCopy(n.spec_summary || ''),
      latencyMs: n.latency_ms != null ? Number(n.latency_ms) : null,
      // 在线、过期、读数是多久以前的，都是后端按采样时间算好的（hakoniwa/status.py）；没给就不当在线
      online: n.online === true,
      stale: Boolean(n.stale),
      sampledAt: n.sampled_at || null,
      readingNote: cleanSpaceCopy(n.reading_note || ''),
      statusLabel: cleanSpaceCopy(n.status_label || '读不到'),
      latest,
      samples,
    };
  });

  const hands = (Array.isArray(ft.hands) ? ft.hands : []).map((h) => {
    const rawHandName = h.name ? cleanSpaceCopy(h.name).replace(/grok-[\d.]+-\w+\s*/gi, '').replace(/MacBook\s*/gi, '') : handDisplayName(h.id);
    const hasRatio = h.has_ratio != null ? Boolean(h.has_ratio) : (h.usage_pct != null || h.remaining_pct != null);
    const usagePct = hasRatio && h.usage_pct != null
      ? Math.max(0, Math.min(100, Math.round(Number(h.usage_pct))))
      : null;
    const remainingPct = hasRatio
      ? (h.remaining_pct != null
        ? Math.max(0, Math.min(100, Number(h.remaining_pct)))
        : (usagePct != null ? 100 - usagePct : null))
      : null;
    return {
      id: h.id || h.name,
      name: rawHandName.replace(/\s{2,}/g, ' ').trim(),
      quotaLabel: cleanSpaceCopy(h.quota_label || h.status || '').replace(/\s+%/g, '%'),
      hasRatio,
      remainingPct,
      usagePct,
      tone: h.tone || (h.healthy === false ? 'warn' : 'ok'),
      healthy: h.healthy !== false,
      outdated: Boolean(h.outdated),
      checkedAt: h.checked_at || null,
    };
  });
  // 额度条是照抄 HG 管理台的：后端同时说「和 HG 的同步现在怎么样」。没给就是读不到，页面不写
  const rawSync = ft.quota_sync && typeof ft.quota_sync === 'object' ? ft.quota_sync : null;
  const quotaSync = rawSync && rawSync.label
    ? { ok: rawSync.ok === true, label: cleanSpaceCopy(rawSync.label) }
    : null;

  // 没有睡眠数时后端给的是状态码。「fresh / ok」只说明数据是新的，原来写成「近期整觉节律平稳」，去掉了
  const sleepDetailMap = {
    unconfigured: '等待睡眠设备同步',
    missing: '还没有睡眠记录',
    stale: '睡眠记录待同步',
  };
  const rawSleepDetail = String(sleepRing.detail || '').trim();
  const normSleepDetail = sleepDetailMap[rawSleepDetail.toLowerCase()]
    || (/^[a-z_-]+$/i.test(rawSleepDetail) ? '' : cleanSpaceCopy(rawSleepDetail));   // 不认识的状态码就不写，不编一句「节律平稳」
  const pickRingDisplay = (ringObj, fallbackStr) => {
    if (ringObj?.display) return cleanSpaceCopy(ringObj.display);
    if (ringObj?.label && /\d|待同步/.test(String(ringObj.label))) return cleanSpaceCopy(ringObj.label);
    return fallbackStr;
  };

  const packOwnerFinance = (block, series, categories, defaultNote) => {
    const rawBudgetN = Number(block.budget_total ?? 0);
    // 空合计不是 0。没折成日元时 month_spent 是 null，写成 0 会把余量画成整笔预算。
    const rawSpentN = presentFinite(block.month_spent ?? block.total_spent);
    const foldedRaw = block.month_spent_folded ?? block.monthSpentFolded;
    const legacySpendN = block.month_spent_in_jpy === false ? null : (block.month_spent ?? block.total_spent);
    const spentBag = moneyBagOrLegacy(block.month_spent_by_currency, legacySpendN, block.currency);
    const budgetBag = moneyBagOrLegacy(block.budget_by_currency, block.budget_total);
    const remBag = moneyBagOrLegacy(block.budget_remaining_by_currency, block.budget_remaining);
    const spentCodeN = soleMoneyCode(spentBag);
    const budgetCodeN = soleMoneyCode(budgetBag);
    const crossN = Boolean(spentCodeN && budgetCodeN && spentCodeN !== budgetCodeN);
    let remN = null;
    if (!crossN && block.budget_remaining != null && block.budget_remaining !== '' && Number.isFinite(Number(block.budget_remaining))) {
      remN = Number(block.budget_remaining);
    } else if (!crossN && spentCodeN && spentCodeN === budgetCodeN) {
      remN = Math.max(0, Number(budgetBag[budgetCodeN]) - Number(spentBag[spentCodeN]));
    }
    const subsBag = moneyBagOrLegacy(
      block.upcoming_subscriptions_by_currency,
      block.upcoming_subscriptions_total ?? block.subscriptions_month,
    );
    return {
      monthSpent: rawSpentN,
      monthSpentFolded: foldedRaw == null ? null : Boolean(foldedRaw),
      monthSpentInJpy: block.month_spent_in_jpy === true ? true : block.month_spent_in_jpy === false ? false : null,
      currency: block.currency ? String(block.currency).toUpperCase() : '',
      expenseNote: cleanSpaceCopy(block.expense_note || ''),
      monthSpentByCurrency: spentBag,
      budgetTotal: Number.isFinite(rawBudgetN) ? rawBudgetN : 0,
      budgetByCurrency: budgetBag,
      budgetRemaining: remN,
      budgetRemainingByCurrency: remBag,
      upcomingSubTotal: Number(block.upcoming_subscriptions_total ?? block.subscriptions_month ?? 0) || 0,
      subscriptionsByCurrency: subsBag,
      undatedSubscriptions: (Array.isArray(block.undated_subscriptions) ? block.undated_subscriptions : []).map((s) => ({
        service: cleanSpaceCopy(s.service || ''),
        plan: cleanSpaceCopy(s.plan || ''),
        amount: Number(s.amount ?? 0) || 0,
        currency: String(s.currency || 'JPY').toUpperCase(),
        period: String(s.period || 'month'),
        monthly: Number(s.monthly ?? s.amount ?? 0) || 0,
      })),
      note: cleanSpaceCopy(block.note || defaultNote),
      series,
      categories,
      recentItems: normalizeRecentTxItems(block, block.books?.includes('合伙卡牌') ? 'company_finance' : 'personal_finance'),
      fx: normalizeLedgerFx(block.fx),
    };
  };

  // 四本账（2026-11-15）：代购、合伙卡牌、自营生意各自一块；个人收支仍是 personalFinance
  const bk = raw.books || {};
  const packBusinessBook = (b, kind) => {
    const block = b && typeof b === 'object' ? b : {};
    return {
      book: cleanSpaceCopy(block.book || ''),
      profitJpy: Number(block.profit_jpy ?? 0) || 0,
      received30d: Number(block.received_30d ?? 0) || 0,
      orders30d: Number(block.orders_30d ?? 0) || 0,
      spent30d: Number(block.spent_30d ?? 0) || 0,
      costMissing: Number(block.cost_missing ?? 0) || 0,
      unsureCount: Number(block.unsure_count ?? 0) || 0,
      unsureRef: block.unsure_ref || { kind, id: 'guess' },
      gaps: (Array.isArray(block.gaps) ? block.gaps : []).map((g) => cleanSpaceCopy(String(g || ''))).filter(Boolean),
      note: cleanSpaceCopy(block.note || ''),
      series: (Array.isArray(block.series) ? block.series : []).map((d) => ({
        date: fmtShortDate(d.date),
        fullDate: d.date || '',
        revenue: Number(d.revenue ?? 0) || 0,
        count: Number(d.count ?? 0) || 0,
        label: stripDatePrefix(d.label || ''),
        ref: d.ref || { kind, id: d.date || 'day' },
      })),
      categories: mapOwnerCategories(block, kind),
      recentItems: normalizeRecentTxItems(block, kind),
    };
  };
  const dg = bk.daigou && typeof bk.daigou === 'object' ? bk.daigou : {};
  const books = {
    daigou: {
      count: Number(dg.count ?? 0) || 0,
      outstandingByCurrency: readMoneyBag(dg.outstanding_by_currency),
      paidByCurrency: readMoneyBag(dg.paid_by_currency),
      backByCurrency: readMoneyBag(dg.back_by_currency),
      paidMonthByCurrency: readMoneyBag(dg.paid_month_by_currency),
      note: cleanSpaceCopy(dg.note || ''),
      items: (Array.isArray(dg.items) ? dg.items : []).map((i) => ({
        id: i.id,
        date: fmtShortDate(i.date),
        fullDate: i.date || '',
        direction: String(i.direction || ''),
        amount: Number(i.amount ?? 0) || 0,
        currency: String(i.currency || 'JPY').toUpperCase(),
        merchant: cleanSpaceCopy(i.merchant || ''),
        person: cleanSpaceCopy(i.person || ''),
        ref: i.ref || { kind: 'book_daigou', id: String(i.id ?? '') },
      })),
    },
    partner: packBusinessBook(bk.partner, 'book_partner'),
    own: packBusinessBook(bk.own, 'book_own'),
  };

  return {
    unavailable: false,
    generatedAt: raw.generated_at || null,   // 后端算这份数的时刻；页面写「N 分钟前更新」
    books,
    personalFinance: packOwnerFinance(pf, personalSeries, personalCategories, '只算个人收支这本账 · 代购和煤炉生意另算 · 退货的不算'),
    companyFinance: packOwnerFinance(cf, companySeries, companyCategories, '仅计公司经营流水 · 与个人生活账分轨'),
    mercariStudio: {
      received30d: Number(mc.received_30d ?? 0),
      inTransitTotal: Number(mc.in_transit_total ?? mc.pending_settlement ?? 0),
      settledCount: Number(mc.settled_count ?? 0),
      // 成本、归属登记到哪一步和缺口清单（后端 shop.digest）；没有就是 null，界面照实写没有
      shop: mc.shop && typeof mc.shop === 'object' ? mc.shop : null,
      series: mercariSeries,
      funnel: mercariFunnel,
    },
    rhythm: {
      // 没有数据时后端给 null：界面写「待同步」，不编分数（原来缺省 84）
      scorePct: rt.score_pct == null ? null : Math.max(0, Math.min(100, Math.round(Number(rt.score_pct)))),
      rings: {
        focus: {
          current: Number(focusRing.current ?? 0),
          target: Number(focusRing.target || 4.0),
          unit: focusRing.unit || 'h',
          label: cleanSpaceCopy(focusRing.name || '深度专注'),
          display: pickRingDisplay(focusRing, `${Number(focusRing.current ?? 0).toFixed(1)}h / ${Number(focusRing.target || 4.0)}h`),
        },
        sleep: {
          current: Number(sleepRing.current ?? 0),
          target: Number(sleepRing.target || 7.5),
          unit: sleepRing.unit || 'h',
          label: cleanSpaceCopy(sleepRing.name || '睡眠'),
          display: pickRingDisplay(sleepRing, sleepRing.current ? `${Number(sleepRing.current).toFixed(1)} 小时` : '待同步'),
          detail: normSleepDetail,
          isToday: sleepRing.is_today == null ? null : Boolean(sleepRing.is_today),
          dayLabel: cleanSpaceCopy(sleepRing.day_label || ''),
        },
        walk: {
          current: Number(walkRing.current ?? 0),
          target: Number(walkRing.target || 45),
          unit: walkRing.unit || 'm',
          label: Number(walkRing.target) >= 500 ? '步数' : '离屏透气',
          display: pickRingDisplay(walkRing, `${Math.round(Number(walkRing.current ?? 0))} / ${Math.round(Number(walkRing.target || 45))}`),
          // 这个数是哪天的（后端给）：不是今天的，页面在数值旁写「昨天」「前天」，不冒充今天
          isToday: walkRing.is_today == null ? null : Boolean(walkRing.is_today),
          dayLabel: cleanSpaceCopy(walkRing.day_label || ''),
        },
      },
      hourly,
      phone: normPhone(rt.phone),
      nijikaNote: cleanSpaceCopy(rt.nijika_note || ''),
    },
    projects, projectsPulseMeta: raw.projects_pulse_meta && typeof raw.projects_pulse_meta === 'object' ? { ok: raw.projects_pulse_meta.ok !== false, sampledAt: raw.projects_pulse_meta.sampled_at || null, unavailable: cleanSpaceCopy(raw.projects_pulse_meta.unavailable || '') } : null,
    fleet: {
      nodes,
      hands,
      quotaSync,
      shieldMuted: Number(ft.shield_today?.muted ?? 0),
      shieldArchived: Number(ft.shield_today?.archived ?? 0),
    },
  };
}

// 手机的屏幕使用：昨天一整天、今天已经同步到的部分、同步到了几点。从没同步过是 null，界面不画这一栏
function normPhoneDay(d) {
  if (!d || typeof d !== 'object') return null;
  const hours = Array.from({ length: 24 }, (_, h) => ({ hour: String(h).padStart(2, '0'), minutes: 0, app: '' }));
  for (const x of Array.isArray(d.hours) ? d.hours : []) {
    const h = Number(x.hour);
    if (Number.isInteger(h) && h >= 0 && h < 24) hours[h] = { hour: hours[h].hour, minutes: Math.round(Number(x.minutes || 0)), app: String(x.top_app || '').slice(0, 30), live: Boolean(x.live) };
  }
  return {
    minutes: Math.round(Number(d.minutes || 0)),
    hours,
    topApps: (Array.isArray(d.top_apps) ? d.top_apps : []).slice(0, 4)
      .map((a) => ({ app: String(a.app || '').slice(0, 30), minutes: Math.round(Number(a.minutes || 0)) })).filter((a) => a.app && a.minutes > 0),
  };
}

export function normPhone(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const when = (v) => { const d = v ? new Date(v) : null; return d && !Number.isNaN(d.getTime()) ? d : null; };
  // live：手机自己实时报的那一路（只含自动化里勾选的 App），从 since 起；now 是此刻开着的 App
  const liveSince = raw.live ? when(raw.live.since) : null;
  return {
    syncedUntil: when(raw.synced_until),
    yesterday: normPhoneDay(raw.yesterday),
    today: normPhoneDay(raw.today),
    live: liveSince ? {
      since: liveSince,
      last: when(raw.live.last),
      now: raw.live.now && raw.live.now.app ? { app: String(raw.live.now.app).slice(0, 30), since: when(raw.live.now.since) } : null,
    } : null,
  };
}

// ============================================================================
// 3. 隐形底册原件抽屉（Cellar Sheet & Search）
// ============================================================================
export async function fetchCellarSheet({ kind, id, label = '' }) {
  if (isFixtureMode()) {
    return buildFixtureCellarSheet({ kind, id, label, txs: FIXTURE_CAL_STATE.txs });
  }
  try {
    const q = new URLSearchParams({ kind: String(kind || 'record'), id: String(id ?? '') });
    const raw = await api(`/api/cellar/sheet?${q.toString()}`);
    return normalizeCellarSheet(raw, { kind, id, label });
  } catch {
    // 回退尝试已有具体集合接口
    if (kind === 'mail' && id) {
      try {
        const msg = await api(`/api/mailbox/messages/${encodeURIComponent(id)}`);
        return normalizeCellarSheet({
          title: msg.subject || '信件原件',
          subtitle: `${msg.from_addr || ''} · ${msg.received_at || ''}`,
          kind_label: '信件原件',
          body_text: msg.body_text || msg.snippet || '',
        }, { kind, id, label });
      } catch { /* ignore */ }
    }
    // 读不到就写读不到（原来这里写死一份「调取成功、保存完好」的假底册）
    return { ...normalizeCellarSheet({ title: label }, { kind, id, label }), unavailable: true };
  }
}

function normalizeRecentTxItems(block = {}, fallbackKind = 'personal_finance') {
  return Array.isArray(block.recent_items)
    ? block.recent_items.map((it) => {
        const amt = Number(it.amount);
        const curr = it.currency || 'JPY';
        const dir = cleanSpaceCopy(it.direction || '支出');
        const signAmt = Number.isFinite(amt) ? (dir === '支出' ? -Math.abs(amt) : Math.abs(amt)) : null;
        const refKind = it.ref?.kind || fallbackKind;
        return {
          id: String(it.id || ''),
          ref: it.ref || (it.id ? { kind: refKind, id: String(it.id) } : null),
          onDate: String(it.on_date || ''),
          direction: dir,
          amount: Number.isFinite(amt) ? amt : 0,
          amountLabel: signAmt != null ? formatLedgerAmount(signAmt, curr, { signed: true }) : '',
          currency: curr,
          category: cleanSpaceCopy(it.category || '其他'),
          merchant: cleanSpaceCopy(it.merchant || ''),
          note: cleanSpaceCopy(it.note || ''),
          book: cleanSpaceCopy(it.book || ''),
          bookBy: cleanSpaceCopy(it.book_by || ''),
          voidReason: cleanSpaceCopy(it.void_reason || ''),
        };
      })
    : [];
}

function normalizeCellarSheet(raw = {}, fallback = {}) {
  return {
    kind: raw.kind || fallback.kind || 'record',
    id: String(raw.id ?? fallback.id ?? ''),
    sheetMode: String(raw.sheet_mode || ''),
    defaultBook: cleanSpaceCopy(raw.default_book || ''),
    owner: cleanSpaceCopy(raw.owner || ''),
    record: raw.record && typeof raw.record === 'object' ? { ...raw.record } : null,
    title: cleanSpaceCopy(raw.title || fallback.label || '底册原件核对'),
    subtitle: cleanSpaceCopy(raw.subtitle || raw.meta || ''),
    kindLabel: cleanSpaceCopy(raw.kind_label || refKindLabel(fallback.kind)),
    verifiedAt: raw.verified_at || '',
    summary: cleanSpaceCopy(raw.summary || ''),
    fields: Array.isArray(raw.fields) ? raw.fields.map((f) => ({ label: cleanSpaceCopy(f.label), value: cleanSpaceCopy(f.value) })) : [],
    bodyText: cleanSpaceCopy(raw.body_text || raw.body || ''),
    items: Array.isArray(raw.items) ? raw.items.map((it) => ({
      id: it.id,
      kind: it.kind || fallback.kind || 'record',
      source: String(it.source || ''),
      sourceLabel: cleanSpaceCopy(it.source_label || ''),
      subKey: String(it.sub_key || ''),
      active: it.active !== false,
      title: cleanSpaceCopy(it.title || it.summary || ''),
      subtitle: cleanSpaceCopy(it.subtitle || it.meta || ''),
      amount: it.amount != null && it.amount !== '' ? formatLedgerAmount(it.amount, it.currency || 'JPY', { signed: Boolean(it.signed) }) : (it.value ? cleanSpaceCopy(it.value) : ''),
      at: it.at || it.date || '',
      record: it.record && typeof it.record === 'object' ? { ...it.record } : null,
      overrideDraft: it.override_draft && typeof it.override_draft === 'object' ? { ...it.override_draft } : null,
    })) : [],
    deliverables: Array.isArray(raw.deliverables) ? raw.deliverables.map((d) => normalizeWorkshopItem(d)) : [],
  };
}

export async function createFinanceRecord(collection, payload) {
  const res = await post(`/api/c/${encodeURIComponent(collection)}`, payload || {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection } }));
  return res?.item || res;
}

export async function updateFinanceRecord(collection, id, payload) {
  if (isFixtureMode() && collection === 'transactions') {
    const hit = FIXTURE_CAL_STATE.txs.find((t) => String(t.id) === String(id));
    if (hit) Object.assign(hit, payload, { amount: Number(payload?.amount ?? hit.amount) });
    window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
    return hit || { id, ...payload };
  }
  const res = await post(`/api/c/${encodeURIComponent(collection)}/${encodeURIComponent(id)}`, payload || {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return res?.item || res;
}

export async function deleteFinanceRecord(collection, id) {
  if (isFixtureMode() && collection === 'transactions') {
    FIXTURE_CAL_STATE.txs = FIXTURE_CAL_STATE.txs.filter((t) => String(t.id) !== String(id));
    window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
    return { ok: true };
  }
  const res = await post(`/api/c/${encodeURIComponent(collection)}/${encodeURIComponent(id)}/delete`, {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return res;
}

/** 底册速查。成功：{ unavailable:false, items }；读不到：{ unavailable:true, items:[] }。
 * 不再在失败时回落到 /api/search 拼一份空结果，装作「没找到」（backend-standard 规范 1）。 */
export async function searchCellar(query, kind = 'all') {
  const mapItem = (it) => ({
    id: it.id,
    kind: it.kind || 'record',
    kindLabel: cleanSpaceCopy(it.kind_label || refKindLabel(it.kind)),
    title: cleanSpaceCopy(it.title || it.summary || ''),
    subtitle: cleanSpaceCopy(it.subtitle || it.snippet || ''),
    at: it.at || it.created_at || '',
    date: it.date || '',   // 日程、日记、经历：那一天（用户时区），点了翻到日历那天
  });
  if (isFixtureMode()) {
    const q = String(query || '').trim().toLowerCase();
    const group = { chat: ['chat_thread'], calendar: ['calendar_event'], life: ['journal', 'life_event'], decision: ['decision', 'project'] }[kind] || [kind];
    const items = FIXTURE_SEARCH_ITEMS.filter((it) => {
      if (kind !== 'all' && !group.includes(it.kind)) return false;
      if (!q) return true;
      return it.title.toLowerCase().includes(q) || it.subtitle.toLowerCase().includes(q);
    });
    return { unavailable: false, items };
  }
  try {
    const p = new URLSearchParams({ q: query || '', kind });
    const raw = await api(`/api/cellar/search?${p.toString()}`);
    const arr = Array.isArray(raw?.items) ? raw.items : (Array.isArray(raw) ? raw : []);
    return { unavailable: false, items: arr.map(mapItem) };
  } catch {
    return { unavailable: true, items: [] };
  }
}

// ============================================================================
// 4. 自留地（Sanctuary）与众编码手工坊（Workshop）API
// ============================================================================
export async function fetchSanctuaryCreations() {
  if (isFixtureMode()) return FIXTURE_SANCTUARY_LIST;
  try {
    const list = await api('/api/sanctuary/creations');
    return Array.isArray(list) ? list : (Array.isArray(list?.items) ? list.items : []);
  } catch (err) {
    return Object.assign([], { unavailable: true, error: err?.message || '自留地暂时读不到' });
  }
}

export async function setCreationPlacement(id, placement) {
  const result = await api(`/api/sanctuary/creations/${encodeURIComponent(id)}`, {
    method: 'PATCH', headers: {'Content-Type':'application/json'}, body:JSON.stringify({placement}),
  });
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed'));
  return result;
}

export async function fetchSanctuaryDetail(idOrSlug) {
  if (isFixtureMode()) {
    return FIXTURE_SANCTUARY_LIST.find((x) => String(x.id) === String(idOrSlug) || x.slug === idOrSlug) || FIXTURE_SANCTUARY_LIST[0];
  }
  return api(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}`);
}

export async function markSanctuarySeen(idOrSlug) {
  if (isFixtureMode()) return { ok: true };
  return post(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/seen`, {}).catch(() => ({ ok: false }));
}

export async function toggleSanctuaryHeart(idOrSlug, heart) {
  if (isFixtureMode()) return { ok: true, user_heart: heart };
  return post(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/heart`, { heart });
}

export async function sanctuaryKvGet(idOrSlug, key) {
  if (isFixtureMode()) {
    return localStorage.getItem(`hk.sanc.fix.${idOrSlug}.${key}`);
  }
  const r = await api(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/kv`);
  return r?.data?.[key] ?? null;
}

export async function sanctuaryKvSet(idOrSlug, key, value) {
  if (isFixtureMode()) {
    try { localStorage.setItem(`hk.sanc.fix.${idOrSlug}.${key}`, String(value ?? '')); } catch { /* ignore */ }
    return { ok: true };
  }
  return api(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/kv/${encodeURIComponent(key)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value: String(value ?? '') }),
  });
}

export async function fetchWorkshopCurtain(deliverableId) {
  if (isFixtureMode()) return FIXTURE_CURTAIN;
  const res = await api(`/api/dev/deliverables/${encodeURIComponent(deliverableId)}/detail`);
  return { deliverable: res?.deliverable || null, diff: res?.diff || '', events: [], events_count: 0 };
}

export async function explainDeliverable() {
  return { ok: false, change_notes: {}, reason: '' };
}

export async function requestGateBrief() {
  return { ok: false, gate_brief: null, item: null, auto_acted: '' };
}

export async function actOnDeliverable(deliverableId, action, payload = {}) {
  if (isFixtureMode()) return { ok: true, state: action === 'merge' ? 'merging' : 'revising' };
  return post(`/api/dev/deliverables/${encodeURIComponent(deliverableId)}/${action}`, payload);
}

// ============================================================================
// 5. 共处意识总线（Presence Snapshot）与陪伴脉搏（Companion Pulse）
// ============================================================================
let presenceTimer = null;
export function syncPresence(snapshot) {
  if (isFixtureMode()) return;
  clearTimeout(presenceTimer);
  presenceTimer = setTimeout(() => {
    post('/api/space/presence', snapshot).catch(() => {});
  }, 260);
}

const HEALTH_METRIC_LABELS = {
  sleep_hours: '睡眠时长',
  deep_sleep_hours: '深睡时长',
  rem_sleep_hours: '快速眼动睡眠',
  core_sleep_hours: '核心睡眠',
  awake_minutes: '夜间清醒',
  resting_heart_rate: '静息心率',
  heart_rate: '心率',
  heart_rate_variability: '心率变异性',
  hrv_ms: '心率变异性',
  walking_heart_rate: '步行平均心率',
  vo2_max: '最大摄氧量',
  respiratory_rate: '呼吸频率',
  blood_oxygen: '血氧饱和度',
  spo2_pct: '血氧饱和度',
  steps: '今日步数',
  step_count: '步数',
  distance_km: '步行与跑步距离',
  walking_running_distance: '步行与跑步距离',
  active_energy_kcal: '活动能量',
  basal_energy_kcal: '静息能量',
  exercise_minutes: '锻炼时长',
  stand_hours: '站立小时数',
  flights_climbed: '已爬楼层',
  walking_speed: '步行速度',
  walking_step_length: '步行步长',
  walking_asymmetry: '步行双侧不对称',
  double_support_pct: '双脚支撑时间占比',
  weight_kg: '体重',
  bmi: '身体质量指数',
  body_fat_pct: '体脂率',
  lean_body_mass_kg: '去脂体重',
  body_temperature: '体温',
  wrist_temperature: '手腕温度变化',
  mindful_minutes: '正念时长',
  time_in_daylight: '日照时长',
  daylight_minutes: '日照时长',
  headphone_audio_db: '耳机音量',
  environmental_audio_db: '环境音量',
  water_ml: '饮水量',
  caffeine_mg: '咖啡因摄入',
  dietary_energy_kcal: '膳食热量',
};

const WEEKDAY_SHORT_ZH = {
  日: '周日',
  一: '周一',
  二: '周二',
  三: '周三',
  四: '周四',
  五: '周五',
  六: '周六',
};

function toValidDate(raw) {
  if (raw instanceof Date) {
    return Number.isNaN(raw.getTime()) ? null : raw;
  }
  const s = String(raw ?? '').trim();
  if (!s) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    const d = new Date(`${s}T00:00:00+09:00`);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

function tokyoCalendarParts(date) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Tokyo',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    weekday: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date).map((p) => [p.type, p.value]));
  const year = Number(parts.year);
  const month = Number(parts.month);
  const day = Number(parts.day);
  const dayIndex = Math.round(Date.UTC(year, month - 1, day) / 86400000);
  const wdRaw = String(parts.weekday || '').replace(/^(?:周|星期)/, '');
  const weekday = WEEKDAY_SHORT_ZH[wdRaw] || `周${wdRaw || '日'}`;
  return {
    year,
    month,
    day,
    dayIndex,
    weekday,
    hour: parts.hour || '00',
    minute: parts.minute || '00',
  };
}

/** 将日程时间格式化为自然的东京时区中文表达（如「今天 16:00」「明天 10:30」「周日 14:00」「今天全天」），绝不裸露原始 ISO 字符串。 */
export function formatFriendlyScheduleTime(startAt, endAt = '', { allDay = false, now = new Date() } = {}) {
  const rawStr = String(startAt ?? '').trim();
  const d = toValidDate(startAt);
  if (!d) return '';
  const nowDate = toValidDate(now) || new Date();
  const tp = tokyoCalendarParts(d);
  const np = tokyoCalendarParts(nowDate);
  const dayDiff = tp.dayIndex - np.dayIndex;
  const isDateOnly = /^\d{4}-\d{2}-\d{2}$/.test(rawStr);
  const isAllDay = Boolean(allDay || isDateOnly);

  let dayWord = '';
  if (dayDiff === 0) dayWord = '今天';
  else if (dayDiff === 1) dayWord = '明天';
  else if (dayDiff === 2) dayWord = '后天';
  else if (dayDiff === -1) dayWord = '昨天';
  else if (dayDiff >= 3 && dayDiff <= 6) dayWord = tp.weekday;
  else if (tp.year === np.year) dayWord = `${tp.month}月${tp.day}日`;
  else dayWord = `${tp.year}年${tp.month}月${tp.day}日`;

  if (isAllDay) return `${dayWord}全天`;
  const clock = `${tp.hour}:${tp.minute}`;
  const endDate = endAt ? toValidDate(endAt) : null;
  if (endDate && endDate.getTime() > d.getTime()) {
    const ep = tokyoCalendarParts(endDate);
    if (ep.dayIndex === tp.dayIndex) {
      return `${dayWord} ${clock}`;
    }
  }
  return `${dayWord} ${clock}`;
}

/** 将最近同步或思考更新时间转为自然中文相对时间（如「刚刚」「25分钟前」「2小时前」「昨天」「3天前」），绝不裸露 ISO 时间戳。 */
export function formatRelativeSyncTime(rawAt, now = new Date()) {
  const d = toValidDate(rawAt);
  if (!d) return '';
  const nowDate = toValidDate(now) || new Date();
  const diffMs = nowDate.getTime() - d.getTime();
  if (diffMs < 0) {
    return formatFriendlyScheduleTime(d, '', { now: nowDate });
  }
  const mins = Math.floor(diffMs / 60000);
  if (mins < 2) return '刚刚';
  if (mins < 60) return `${mins}分钟前`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}小时前`;
  const tp = tokyoCalendarParts(d);
  const np = tokyoCalendarParts(nowDate);
  const dayGap = np.dayIndex - tp.dayIndex;
  if (dayGap === 1) return '昨天';
  if (dayGap >= 2 && dayGap < 7) return `${dayGap}天前`;
  return tp.year === np.year ? `${tp.month}月${tp.day}日` : `${tp.year}年${tp.month}月${tp.day}日`;
}

/** 面向陪伴脉搏展区的可读格式化：ISO 时间戳转自然中文、已知健康指标名转中文，保留正常编号与代码标识符不删字。 */
export function scrubCompanionText(raw, { now = new Date() } = {}) {
  if (raw == null) return '';
  let text = String(raw);
  // 1. 将文本中夹带的 ISO 时间戳替换为自然中文时间
  text = text.replace(
    /\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})\b/g,
    (iso) => formatFriendlyScheduleTime(iso, '', { now }) || '',
  );
  // 2. 将已知健康指标 snake_case 映射为中文，未知标识符原样保留（不动 URL）
  text = text.split(/(https?:\/\/\S+)/gi).map((seg, idx) => {
    if (idx % 2 === 1) return seg;
    return seg.replace(/`?\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b`?/gi, (match, token) => {
      const mapped = HEALTH_METRIC_LABELS[String(token).toLowerCase()];
      return mapped || match;
    });
  }).join('');
  return cleanSpaceCopy(text)
    .replace(/[·•]\s*[·•]/g, '·')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

export function formatWishPrice(val, currency = 'JPY') {
  const num = Number(val);
  if (!Number.isFinite(num) || num <= 0) return '';
  const cur = String(currency || 'JPY').trim().toUpperCase();
  if (cur === 'USD') {
    return `$${num.toLocaleString('en-US', { maximumFractionDigits: 2 })}`;
  }
  if (cur === 'EUR') {
    return `€${num.toLocaleString('en-US', { maximumFractionDigits: 2 })}`;
  }
  return formatYen(num);
}

let _viewerDetected = false;
let _viewerCheckPromise = null;

export function isViewerSessionSync() {
  return _viewerDetected;
}

export function markViewerReadOnly(flag = true) {
  _viewerDetected = Boolean(flag);
}

export async function detectViewerSession() {
  if (isFixtureMode()) return _viewerDetected;
  if (_viewerDetected) return true;
  if (_viewerCheckPromise) return _viewerCheckPromise;
  _viewerCheckPromise = (async () => {
    try {
      if (typeof fetch !== 'function') return false;
      const r = await fetch('/api/auth/state', { credentials: 'same-origin' });
      if (!r.ok) return false;
      const st = await r.json();
      if (st?.read_only === true || String(st?.device || '').startsWith('viewer:')) {
        _viewerDetected = true;
        return true;
      }
      return false;
    } catch {
      return false;
    } finally {
      _viewerCheckPromise = null;
    }
  })();
  return _viewerCheckPromise;
}

function normalizeScheduleItem(raw = {}, now = new Date()) {
  if (!raw || typeof raw !== 'object') return null;
  const title = scrubCompanionText(raw.title ?? '', { now });
  if (!title) return null;
  const startRaw = raw.start_at ?? raw.startAt ?? '';
  const endRaw = raw.end_at ?? raw.endAt ?? '';
  const allDay = Boolean(raw.all_day ?? raw.allDay ?? /^\d{4}-\d{2}-\d{2}$/.test(String(startRaw).trim()));
  const startDate = toValidDate(startRaw);
  if (!startDate) return null;
  const endDate = toValidDate(endRaw);
  const rawUndo = raw.undo_item_id ?? raw.undoItemId;
  const undoNum = rawUndo != null && rawUndo !== '' ? Number(rawUndo) : NaN;
  const undoItemId = Number.isFinite(undoNum) && undoNum > 0 ? undoNum : null;
  const isLocal = Boolean(raw.is_local ?? raw.isLocal);
  return {
    id: String(raw.id ?? undoItemId ?? `${title}-${startDate.getTime()}`),
    title,
    startAt: startDate.toISOString(),
    endAt: endDate ? endDate.toISOString() : '',
    startMs: startDate.getTime(),
    endMs: endDate ? endDate.getTime() : null,
    allDay,
    location: scrubCompanionText(raw.location ?? '', { now }),
    isLocal,
    undoItemId,
    timeText: formatFriendlyScheduleTime(startDate, endDate || '', { allDay, now }),
  };
}

/** 筛选未来 48 小时内即将开始（或当前正在进行 / 今明全天）的近期日程，按开始时间升序最多取 limit 条。 */
export function filterDeskUpcoming48h(scheduleList, now = new Date(), limit = 2) {
  if (!Array.isArray(scheduleList) || limit <= 0) return [];
  const nowDate = toValidDate(now) || new Date();
  const nowMs = nowDate.getTime();
  const horizonMs = nowMs + 48 * 3600 * 1000;
  const gracePastMs = nowMs - 15 * 60 * 1000;
  const np = tokyoCalendarParts(nowDate);

  return scheduleList
    .map((item) => (item && typeof item.startMs === 'number' && item.timeText
      ? { ...item, timeText: formatFriendlyScheduleTime(item.startAt, item.endAt, { allDay: item.allDay, now: nowDate }) }
      : normalizeScheduleItem(item, nowDate)))
    .filter(Boolean)
    .filter((item) => {
      if (item.allDay) {
        const tp = tokyoCalendarParts(new Date(item.startMs));
        const diff = tp.dayIndex - np.dayIndex;
        return diff === 0 || diff === 1;
      }
      if (item.endMs != null && item.endMs <= nowMs) return false;
      const ongoing = item.startMs <= nowMs && (item.endMs != null ? item.endMs > nowMs : item.startMs >= gracePastMs);
      const within48h = item.startMs >= nowMs && item.startMs <= horizonMs;
      return ongoing || within48h;
    })
    .sort((a, b) => a.startMs - b.startMs)
    .slice(0, limit);
}

/** 筛选未来 7 天内的日程列表（用于身心节律页），按开始时间升序。 */
export function filterUpcoming7d(scheduleList, now = new Date()) {
  if (!Array.isArray(scheduleList)) return [];
  const nowDate = toValidDate(now) || new Date();
  const nowMs = nowDate.getTime();
  const horizonMs = nowMs + 7 * 86400 * 1000;
  const gracePastMs = nowMs - 30 * 60 * 1000;
  const np = tokyoCalendarParts(nowDate);

  return scheduleList
    .map((item) => (item && typeof item.startMs === 'number' && item.timeText
      ? { ...item, timeText: formatFriendlyScheduleTime(item.startAt, item.endAt, { allDay: item.allDay, now: nowDate }) }
      : normalizeScheduleItem(item, nowDate)))
    .filter(Boolean)
    .filter((item) => {
      if (item.allDay) {
        const tp = tokyoCalendarParts(new Date(item.startMs));
        const diff = tp.dayIndex - np.dayIndex;
        return diff >= 0 && diff <= 7;
      }
      if (item.endMs != null && item.endMs <= nowMs) return false;
      const ongoing = item.startMs <= nowMs && (item.endMs != null ? item.endMs > nowMs : item.startMs >= gracePastMs);
      return ongoing || (item.startMs >= nowMs && item.startMs <= horizonMs);
    })
    .sort((a, b) => a.startMs - b.startMs);
}

function normalizeHitWish(raw = {}, now = new Date()) {
  if (!raw || typeof raw !== 'object') return null;
  const title = scrubCompanionText(raw.title ?? '', { now });
  if (!title) return null;
  const currentPrice = raw.current_price ?? raw.currentPrice;
  const targetPrice = raw.target_price ?? raw.targetPrice;
  const currency = String(raw.currency || 'JPY').trim().toUpperCase();
  const priceNum = Number(currentPrice);
  const priceText = Number.isFinite(priceNum) && priceNum > 0 ? formatWishPrice(priceNum, currency) : '';
  const rawUrl = String(raw.url ?? '').trim();
  const safeUrl = /^https?:\/\//i.test(rawUrl) ? rawUrl : '';
  return {
    id: raw.id ?? raw.slug ?? title,
    slug: String(raw.slug ?? ''),
    title,
    currentPrice: Number.isFinite(priceNum) ? priceNum : null,
    targetPrice: Number.isFinite(Number(targetPrice)) ? Number(targetPrice) : null,
    currency,
    priceText,
    targetPriceText: Number.isFinite(Number(targetPrice)) && Number(targetPrice) > 0
      ? formatWishPrice(Number(targetPrice), currency)
      : '',
    hitSummary: scrubCompanionText(raw.hit_summary ?? raw.hitSummary ?? '', { now }),
    url: safeUrl,
  };
}

export function selectDeskHitWishes(wishesList, limit = 2, { now = new Date() } = {}) {
  if (!Array.isArray(wishesList) || limit <= 0) return [];
  return wishesList
    .map((w) => (w && typeof w.priceText === 'string' && w.title ? w : normalizeHitWish(w, now)))
    .filter(Boolean)
    .slice(0, limit);
}

function normalizeThoughtItem(raw = {}, now = new Date()) {
  if (!raw || typeof raw !== 'object') return null;
  const title = scrubCompanionText(raw.title ?? '', { now });
  const view = scrubCompanionText(raw.view ?? '', { now });
  const question = scrubCompanionText(raw.question ?? '', { now });
  const toSay = scrubCompanionText(raw.to_say ?? raw.toSay ?? '', { now });
  if (!title && !view && !question && !toSay) return null;
  const updatedRaw = raw.updated_at ?? raw.updatedAt ?? '';
  return {
    id: raw.id ?? raw.key ?? title,
    key: String(raw.key ?? ''),
    origin: String(raw.origin ?? 'self'),
    title: title || '新记下的想法',
    view,
    question,
    toSay,
    updatedAt: String(updatedRaw || ''),
    timeText: formatRelativeSyncTime(updatedRaw, now),
  };
}

function formatMetricNumber(num) {
  if (!Number.isFinite(num)) return '';
  if (Number.isInteger(num)) return num.toLocaleString('en-US');
  const rounded = Math.round(num * 100) / 100;
  return String(rounded);
}

/** 按 category 聚合 32 类身心健康指标；空值、缺失值严格跳过，绝不伪造 0。 */
export function groupHealthHighlights(highlights, now = new Date()) {
  if (!Array.isArray(highlights)) return [];
  const nowDate = toValidDate(now) || new Date();
  const byCat = new Map();

  for (const raw of highlights) {
    if (!raw || typeof raw !== 'object') continue;
    const rawVal = raw.value;
    if (rawVal === null || rawVal === undefined || rawVal === '' || typeof rawVal === 'boolean') continue;
    const valNum = Number(rawVal);
    if (!Number.isFinite(valNum)) continue;

    const metricKey = String(raw.metric || '').trim().toLowerCase();
    const fallbackLabel = HEALTH_METRIC_LABELS[metricKey] || '';
    const cleanedLabel = scrubCompanionText(raw.label || fallbackLabel, { now: nowDate }) || fallbackLabel;
    if (!cleanedLabel) continue;

    const category = scrubCompanionText(raw.category || '身心节律', { now: nowDate }) || '身心节律';
    const unit = scrubCompanionText(raw.unit || '', { now: nowDate });
    const trend7d = Array.isArray(raw.trend_7d ?? raw.trend7d)
      ? (raw.trend_7d ?? raw.trend7d)
          .filter((v) => v !== null && v !== undefined && v !== '' && typeof v !== 'boolean')
          .map((v) => Number(v))
          .filter((v) => Number.isFinite(v))
          .slice(-7)
      : [];
    const recordedRaw = raw.recorded_at ?? raw.recordedAt ?? '';
    const syncText = formatRelativeSyncTime(recordedRaw, nowDate);

    const item = {
      metric: metricKey || cleanedLabel,
      label: cleanedLabel,
      category,
      value: valNum,
      valueText: formatMetricNumber(valNum),
      unit,
      recordedAt: String(recordedRaw || ''),
      syncText,
      trend7d,
    };

    if (!byCat.has(category)) byCat.set(category, []);
    byCat.get(category).push(item);
  }

  return Array.from(byCat.entries()).map(([category, items]) => ({ category, items }));
}

export function normalizeCompanionPulse(raw = {}, { now = new Date(), isViewer = false } = {}) {
  const safe = raw && typeof raw === 'object' ? raw : {};
  const nowDate = toValidDate(now) || new Date();
  const upcomingSchedule = (Array.isArray(safe.upcoming_schedule) ? safe.upcoming_schedule : (Array.isArray(safe.upcomingSchedule) ? safe.upcomingSchedule : []))
    .map((s) => normalizeScheduleItem(s, nowDate))
    .filter(Boolean)
    .sort((a, b) => a.startMs - b.startMs);

  const nijikaThoughts = (Array.isArray(safe.nijika_thoughts) ? safe.nijika_thoughts : (Array.isArray(safe.nijikaThoughts) ? safe.nijikaThoughts : []))
    .map((t) => normalizeThoughtItem(t, nowDate))
    .filter(Boolean);

  const hitWishes = (Array.isArray(safe.hit_wishes) ? safe.hit_wishes : (Array.isArray(safe.hitWishes) ? safe.hitWishes : []))
    .map((w) => normalizeHitWish(w, nowDate))
    .filter(Boolean);

  const dueSoon = (Array.isArray(safe.due_soon) ? safe.due_soon : (Array.isArray(safe.dueSoon) ? safe.dueSoon : []))
    .map(normalizeDueItem)
    .filter(Boolean);

  const rawHighlights = Array.isArray(safe.health_highlights)
    ? safe.health_highlights
    : (Array.isArray(safe.healthHighlights) ? safe.healthHighlights : []);
  const healthGroups = groupHealthHighlights(rawHighlights, nowDate);
  const healthHighlights = healthGroups.flatMap((g) => g.items);

  return {
    ok: Boolean(safe.ok !== false),
    isViewer: Boolean(isViewer || safe.read_only || safe.is_viewer || _viewerDetected),
    upcomingSchedule,
    nijikaThoughts,
    hitWishes,
    dueSoon,
    healthHighlights,
    healthGroups,
  };
}

const DUE_WHEN = ['今天', '明天', '后天'];
/** 快到期的一件事（2026-11-15 用户决定早上台面放到期提醒）：{kind, label, title, date, days_left} → 带「今天 / 明天 / 3 天后」。 */
export function normalizeDueItem(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const title = cleanSpaceCopy(String(raw.title || '').trim());
  const daysLeft = Number(raw.days_left ?? raw.daysLeft);
  if (!title || !Number.isFinite(daysLeft) || daysLeft < 0) return null;
  return {
    kind: String(raw.kind || 'renew'),
    label: cleanSpaceCopy(String(raw.label || '').trim()) || '到期',
    title,
    date: String(raw.date || ''),
    daysLeft,
    whenText: DUE_WHEN[daysLeft] || `${daysLeft} 天后`,
  };
}

const fixtureUndoneScheduleIds = new Set();
const fixtureDismissedThoughtIds = new Set();

function buildFixtureCompanionPulse(now = new Date()) {
  const baseMs = (toValidDate(now) || new Date()).getTime();
  const isoPlusHours = (h) => new Date(baseMs + h * 3600 * 1000).toISOString();
  return {
    ok: true,
    upcoming_schedule: [
      {
        id: 'sched-example_univ-1',
        title: '示例大学组会讨论',
        start_at: isoPlusHours(4),
        end_at: isoPlusHours(5.5),
        all_day: false,
        location: '示例校区 A 号楼',
        is_local: true,
        undo_item_id: 199,
      },
      {
        id: 'sched-shimokita-2',
        title: '示例街区唱片店取预订黑胶',
        start_at: isoPlusHours(26),
        end_at: isoPlusHours(27),
        all_day: false,
        location: '示例街区',
        is_local: false,
        undo_item_id: null,
      },
      {
        id: 'sched-slides-3',
        title: '核对实验章定稿幻灯片',
        start_at: isoPlusHours(96),
        end_at: isoPlusHours(98),
        all_day: false,
        location: '研究室',
        is_local: true,
        undo_item_id: 203,
      },
    ].filter((s) => !fixtureUndoneScheduleIds.has(s.undo_item_id)),
    nijika_thoughts: [
      {
        id: 14,
        key: 'sleep-and-paper-pace',
        origin: 'self',
        title: '这几天写论文到深夜后的晨间节奏',
        view: '我留意到你前两天过了凌晨一点才睡，但第二天下午改实验表那两个小时反而特别顺，说明你适合把机械核对留在上午，整块推导放在午后。',
        question: '周五组会前要不要把周四晚上的提醒调早半小时，留一点散步听歌的空档？',
        to_say: '实验数据已经跑得很扎实啦，今晚别熬太晚，早点歇着我也陪你听张专辑。',
        updated_at: isoPlusHours(-2),
      },
      {
        id: 15,
        key: 'vinyl-wish-watch',
        origin: 'self',
        title: '蹲守清单里那张初回黑胶降进心理价了',
        view: '最近日元汇率和二手盘挂牌价刚好同时松了一点，品相写着带侧标无划痕，比上周看的几张都干净。',
        question: '',
        to_say: '要是这周预算宽裕，这张可以顺手收下来犒劳一下写完第三节的自己。',
        updated_at: isoPlusHours(-5),
      },
    ].filter((t) => !fixtureDismissedThoughtIds.has(t.id)),
    hit_wishes: [
      {
        id: 1,
        slug: 'example_band-vinyl-first-press',
        title: '示例乐队 初回限定黑胶特典盘',
        target_price: 5000,
        current_price: 4500,
        currency: 'JPY',
        hit_summary: '品相带侧标，比你的心理价低了 ¥500',
        url: 'https://jp.mercari.com/item/m123456789',
      },
    ],
    health_highlights: [
      { metric: 'sleep_hours', label: '睡眠时长', category: '睡眠与恢复', value: 6.8, unit: '小时', recorded_at: isoPlusHours(-3), trend_7d: [6.2, 6.5, 7.1, 6.4, 6.0, 7.2, 6.8] },
      { metric: 'deep_sleep_hours', label: '深睡时长', category: '睡眠与恢复', value: 1.4, unit: '小时', recorded_at: isoPlusHours(-3), trend_7d: [1.1, 1.3, 1.5, 1.2, 1.0, 1.6, 1.4] },
      { metric: 'resting_heart_rate', label: '静息心率', category: '心肺与体能', value: 58, unit: '次/分', recorded_at: isoPlusHours(-1), trend_7d: [60, 59, 58, 61, 59, 57, 58] },
      { metric: 'heart_rate_variability', label: '心率变异性', category: '心肺与体能', value: 54, unit: '毫秒', recorded_at: isoPlusHours(-1), trend_7d: [48, 51, 53, 46, 50, 56, 54] },
      { metric: 'steps', label: '今日步数', category: '日常活动', value: 6840, unit: '步', recorded_at: isoPlusHours(-0.4), trend_7d: [5200, 7400, 8100, 4900, 6300, 9200, 6840] },
      { metric: 'active_energy_kcal', label: '活动能量', category: '日常活动', value: 386, unit: '千卡', recorded_at: isoPlusHours(-0.4), trend_7d: [310, 420, 460, 290, 355, 510, 386] },
      { metric: 'time_in_daylight', label: '日照时长', category: '日常活动', value: 42, unit: '分钟', recorded_at: isoPlusHours(-2), trend_7d: [25, 38, 50, 20, 35, 65, 42] },
      { metric: 'weight_kg', label: '体重', category: '身体测量', value: 63.4, unit: '千克', recorded_at: isoPlusHours(-6), trend_7d: [63.8, 63.6, 63.5, 63.5, 63.4, 63.5, 63.4] },
    ],
  };
}

export function createEmptyCompanionPulse(isViewer = _viewerDetected) {
  return {
    ok: false,
    isViewer: Boolean(isViewer),
    upcomingSchedule: [],
    nijikaThoughts: [],
    hitWishes: [],
    dueSoon: [],
    healthHighlights: [],
    healthGroups: [],
  };
}

/** 获取陪伴脉搏聚合数据（日程、她在想什么、心愿好价、32 类健康指标）。
 * 失败时仍返回空脉搏（不阻塞观测台等），但带 unavailable=true，台面据此说「近况读不到」而不是装没事。 */
export async function fetchCompanionPulse({ now = new Date() } = {}) {
  if (isFixtureMode()) {
    return normalizeCompanionPulse(buildFixtureCompanionPulse(now), { now, isViewer: _viewerDetected });
  }
  try {
    const [raw, viewerFlag] = await Promise.all([
      api('/api/space/companion_pulse'),
      detectViewerSession(),
    ]);
    return normalizeCompanionPulse(raw, { now, isViewer: viewerFlag });
  } catch {
    const empty = createEmptyCompanionPulse(_viewerDetected);
    empty.unavailable = true;
    return empty;
  }
}

/** 一键撤回本地新增的日程项：POST /api/space/schedule/undo {"undo_item_id": <number>} */
export async function undoSchedule(undoItemId) {
  const numId = Number(undoItemId);
  if (!Number.isFinite(numId) || numId <= 0) {
    throw new Error('无效的日程撤回编号');
  }
  if (isFixtureMode()) {
    fixtureUndoneScheduleIds.add(numId);
    return { ok: true, item: { id: numId } };
  }
  try {
    return await post('/api/space/schedule/undo', { undo_item_id: numId });
  } catch (err) {
    const msg = String(err?.message || '');
    if (msg.includes('只读') || msg.includes('read_only') || msg.includes('403')) {
      _viewerDetected = true;
    }
    throw err;
  }
}

/** 收起「她在想什么」里的一条挂念（静音归档）：POST /api/heart/concerns/<id> {"mark": "mute"} */
export async function dismissNijikaThought(concernId) {
  const numId = Number(concernId);
  if (!Number.isFinite(numId) || numId <= 0) {
    throw new Error('无效的挂念编号');
  }
  if (isFixtureMode()) {
    fixtureDismissedThoughtIds.add(numId);
    return { ok: true, id: numId, status: 'muted' };
  }
  try {
    return await post(`/api/heart/concerns/${numId}`, { mark: 'mute' });
  } catch (err) {
    const msg = String(err?.message || '');
    if (msg.includes('只读') || msg.includes('read_only') || msg.includes('403')) {
      _viewerDetected = true;
    }
    throw err;
  }
}

// ============================================================================
// 6. 本地调优高保真夹具（仅 ?fixture=1 时激活，用于多视口像素级自检，绝不混入生产）
// ============================================================================
const FIXTURE_DESK = {
  version: 4,
  can_rollback: true,
  mode: 'flow',
  reason_note: '上午论文实验章刚收尾，我先把发表对比表搭好了，顺手填完最轻松',
  manifest: {
    lead_compass: {
      id: 'dossier-example_univ-1119',
      kicker: '眼下最顺手的一步 · 距 11/19 示例大学发表还有 7 天',
      title: '核对第 3 节消融实验对比表，顺手定下周五组会幻灯片主轴',
      why_now: '你昨晚把核心跑分跑完了，趁记忆最热把结论句定下来，晚上就能安心听歌歇着。',
      half_step_title: '助手已替你先铺好的半步底稿',
      half_step: '已按示例大学惯用体例整理好「基线组 / 蒸馏门控组 / 端到端延迟」三列 Markdown 对照表，并从上周干事来信里摘出了 15 分钟发表加 5 分钟提问的时间分配提示。',
      next_label: '展开底稿接着完善',
      dossier_slug: 'example_univ-seminar-1119',
      evidence_refs: [
        { kind: 'mail', id: 'seminar-1108', label: '干事日程原信' },
        { kind: 'goal', id: 'example_univ-2026', label: '发表里程碑' },
      ],
    },
    curated_cards: [
      {
        id: 'card-mail-seminar',
        kind: 'mail_draft',
        badge: '待点头回信',
        title: '回复示例大学干事：确认下周三发表题目与投影转接头',
        summary: '已按自然研究室敬语拟好简短回信，核对题目日文表述无误即可直接发出。',
        action_label: '审阅并发送',
        evidence_refs: [{ kind: 'mail', id: 'seminar-1108', label: '来信原文' }],
      },
      {
        id: 'card-wish-lens',
        kind: 'wish',
        badge: '心愿好价',
        title: '你上月提过的富士 XF 35mm F1.4 在中野相机店刚降到良品的低位',
        summary: '成色 AB+ 带原厂遮光罩，比平时均价低了约 ¥6,800，顺手替你把商品页留好了。',
        action_label: '查看详情页',
        evidence_refs: [{ kind: 'wish', id: 'xf35-f14', label: '比价记录' }],
      },
    ],
    workshop_strip: {
      active_count: 1,
      items: [
        {
          id: 19,
          deliverable_id: 19,
          item_id: 108,
          project: '煤炉管家',
          title: '补上日元汇率跌破阈值时的锁汇醒目提醒条',
          summary: '昨晚巡检发现最近汇率波动快，已在独立分支试做出锁汇提醒开关，14 项关联检查全部通过。',
          coder_hand: 'cursor-grok',
          state: 'ready',
          touches_ui: true,
          test_passed: 14,
          test_failed: 0,
          diff_stat: '3 files changed, +118 -14',
          files_changed: ['mercari_web/fx_banner.js', 'mercari_web/fx_banner.css', 'tests/test_fx_threshold.py'],
          screenshots: [
            {
              label: '改前 · 经营台顶栏',
              url: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 800"><rect width="1280" height="800" fill="#181412"/><rect x="80" y="72" width="1120" height="68" rx="16" fill="#26201c"/><text x="120" y="114" fill="#d8cfc4" font-size="24" font-family="sans-serif">煤炉经营台 · 当前汇率 0.0471</text><rect x="80" y="180" width="540" height="240" rx="20" fill="#241e1a"/><text x="120" y="246" fill="#9c9084" font-size="20" font-family="sans-serif">近 30 日落袋净利</text><text x="120" y="320" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">+¥142,800</text><rect x="660" y="180" width="540" height="240" rx="20" fill="#241e1a"/><text x="700" y="246" fill="#9c9084" font-size="20" font-family="sans-serif">国际在途包裹</text><text x="700" y="320" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">9 单 · ¥86,500</text></svg>'),
            },
            {
              label: '改后 · 经营台顶栏',
              url: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 800"><rect width="1280" height="800" fill="#181412"/><rect x="80" y="72" width="1120" height="68" rx="16" fill="#26201c"/><text x="120" y="114" fill="#d8cfc4" font-size="24" font-family="sans-serif">煤炉经营台 · 当前汇率 0.0471</text><rect x="80" y="164" width="1120" height="76" rx="16" fill="#463018"/><circle cx="122" cy="202" r="8" fill="#ffb86c"/><text x="148" y="210" fill="#ffe4c2" font-size="22" font-weight="600" font-family="sans-serif">当前汇率 0.0471 已入好价区间 · 2 件蹲守清单可锁汇拍下</text><rect x="980" y="182" width="184" height="40" rx="20" fill="#e59a46"/><text x="1022" y="209" fill="#241608" font-size="18" font-weight="700" font-family="sans-serif">查看待拍清单</text><rect x="80" y="268" width="540" height="240" rx="20" fill="#241e1a"/><text x="120" y="334" fill="#9c9084" font-size="20" font-family="sans-serif">近 30 日落袋净利</text><text x="120" y="408" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">+¥142,800</text><rect x="660" y="268" width="540" height="240" rx="20" fill="#241e1a"/><text x="700" y="334" fill="#9c9084" font-size="20" font-family="sans-serif">国际在途包裹</text><text x="700" y="408" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">9 单 · ¥86,500</text></svg>'),
            },
          ],
        },
      ],
    },
    sanctuary_peek: {
      id: 1,
      slug: 'movie-scratch',
      title: '待看电影刮刮卡',
      nijika_words: '周末想放松时刮开涂层挑一部好片子吧~',
      unseen_count: 2,
    },
    shield_whisper: {
      muted_count: 16,
      auto_ledger_count: 2,
      auto_fixed_count: 1,
      ref_kind: 'shield',
    },
  },
};

const FIXTURE_OBSERVATORY = {
  personal_finance: {
    month_spent: 84600,
    budget_total: 160000,
    budget_remaining: 75400,
    upcoming_subscriptions_total: 79045,
    upcoming_subscriptions_by_currency: { JPY: 79045 },
    undated_subscriptions: [
      { service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', monthly: 8470 },
      { service: '谷歌 20X Ultra', plan: '', amount: 420, currency: 'CNY', period: 'month', monthly: 420 },
    ],
    note: '仅计个人开销与订阅 · 代购周转金独立分轨',
    daily_series: [
      { date: '10/30', amount: 3200, label: '示例大学生协午餐与专业书' },
      { date: '11/01', amount: 5800, label: '纪伊国屋书店文献与咖啡' },
      { date: '11/03', amount: 2450, label: '日常买菜与地铁通勤' },
      { date: '11/05', amount: 8900, label: '示例街区黑胶唱片与晚餐' },
      { date: '11/07', amount: 3100, label: '超市食材采购' },
      { date: '11/09', amount: 4600, label: '朋友聚餐分摊' },
      { date: '11/10', amount: 2180, label: '日常茶饮与便当' },
      { date: '11/12', amount: 2950, label: '今日研究室咖啡与交通' },
    ],
    categories: [
      { name: '日常餐饮与茶叙', amount: 36400, ratio: 43 },
      { name: '研究书刊与黑胶', amount: 24800, ratio: 29 },
      { name: '东京交通出行', amount: 13200, ratio: 16 },
      { name: '个人数字订阅', amount: 10200, ratio: 12 },
    ],
  },
  mercari_studio: {
    received_30d: 142800,
    in_transit_total: 86500,
    settled_count: 18,
    shop: {
      orders: 18,
      mine: { profit_jpy: 61200, unassigned: { orders: 2 } },
      cost: { known_orders: 6, estimated_orders: 1, missing_orders: 10 },
      gaps: ['10 笔没登记进货成本，先按 0 算，补上以后利润会变少', '2 笔看不出是卡牌还是谷子，没算进来'],
    },
    daily_series: [
      { date: '10/31', revenue: 6800, count: 1, label: '实收 ¥6,800 · 1 单' },
      { date: '11/02', revenue: 14200, count: 3, label: '实收 ¥14,200 · 3 单' },
      { date: '11/04', revenue: 9500, count: 2, label: '实收 ¥9,500 · 2 单' },
      { date: '11/06', revenue: 19600, count: 4, label: '实收 ¥19,600 · 4 单' },
      { date: '11/08', revenue: 11400, count: 2, label: '实收 ¥11,400 · 2 单' },
      { date: '11/10', revenue: 16800, count: 3, label: '实收 ¥16,800 · 3 单' },
      { date: '11/11', revenue: 18200, count: 2, label: '实收 ¥18,200 · 2 单' },
      { date: '11/12', revenue: 9300, count: 2, label: '实收 ¥9,300 · 2 单' },
    ],
    funnel: [
      { stage: 'watch', label: '锁汇蹲守待拍', count: 2, amount: 14800 },
      { stage: 'paid', label: '已拍待卖家发货', count: 4, amount: 31200 },
      { stage: 'shipping', label: '国际与日本在途', count: 9, amount: 86500 },
      { stage: 'settled', label: '本周已收货落袋', count: 18, amount: 142800 },
    ],
  },
  rhythm_telemetry: {
    score_pct: 87,
    rings: {
      focus: { current: 4.8, target: 5.5, label: '深度创造', display: '4.8h / 5.5h' },
      sleep: { current: 7.4, target: 7.5, label: '昨夜睡眠', display: '7h 25m', detail: '23:40 入睡 · 恢复良好' },
      walk: { current: 42, target: 45, label: '离屏透气', display: '42m / 45m' },
    },
    hourly_spectrum: [
      { hour: '09', minutes: 48, kind: 'create', label: '论文消融实验核验 48m' },
      { hour: '10', minutes: 55, kind: 'create', label: '箱庭空间视觉打磨 55m' },
      { hour: '11', minutes: 44, kind: 'read', label: '示例大学文献精读 44m' },
      { hour: '12', minutes: 20, kind: 'rest', label: '午休散步与午餐' },
      { hour: '13', minutes: 50, kind: 'create', label: '实验图表排版 50m' },
      { hour: '14', minutes: 52, kind: 'create', label: '代购汇率模块联调 52m' },
      { hour: '15', minutes: 28, kind: 'rest', label: '下午茶与听歌放空' },
      { hour: '16', minutes: 46, kind: 'read', label: '日语发表讲稿润色 46m' },
      { hour: '17', minutes: 38, kind: 'talk', label: '邮件与日常整理 38m' },
      { hour: '19', minutes: 32, kind: 'rest', label: '晚餐与音栖慢听' },
    ],
    nijika_note: '昨晚十一点四十就睡了，今天上午连续心流时长比周二高出不少！四点半左右记得离开屏幕去窗边伸个懒腰哦。',
  },
  projects_momentum: [
    { id: 'project:箱庭', slug: '箱庭', name: '箱庭', milestone: '全景视界去假数与四机实时波动图合流', progress_pct: null, active_days_7d: 3, deliverables_7d: 9, awaiting_count: 1, series: [0, 0, 0, 0, 2, 4, 3], status_label: '1 份等你点头', activity_label: '7日 9 次改动' },
    { id: 'project:Mercari补货与经营系统', slug: 'Mercari补货与经营系统', name: 'Mercari补货与经营系统', milestone: '在途单与实收核对分轨运行', progress_pct: null, active_days_7d: 2, deliverables_7d: 2, awaiting_count: 0, series: [0, 0, 1, 0, 0, 1, 0], status_label: '近7日有推进', activity_label: '7日 2 次改动' },
    { id: 'project:示例大学研究与组会', slug: '示例大学研究与组会', name: '示例大学研究与组会', milestone: '11/19 示例大学发表评测对照表整理中', progress_pct: null, active_days_7d: 0, deliverables_7d: 0, awaiting_count: 0, series: [0, 0, 0, 0, 0, 0, 0], status_label: '在推进', activity_label: '11/12 更新' },
    { id: 'project:年轮', slug: '年轮', name: '年轮', milestone: '长期共同记忆读写运行中', progress_pct: null, active_days_7d: 0, deliverables_7d: 0, awaiting_count: 0, series: [0, 0, 0, 0, 0, 0, 0], status_label: '在推进', activity_label: '11/11 更新' },
  ],
  fleet_telemetry: {
    nodes: [
      {
        id: 'agent_host_15-nijika',
        sample_key: 'home',
        name: '助手书房（agent_host_15）',
        role: '唯一对话与策展主脑',
        spec_summary: 'Desktop Workstation · 32 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 12.4, mem_pct: 54.2, mem_used_gb: 16.9, mem_total_gb: 31.1, gpu_pct: 6.0, vram_pct: 71.2, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 31 },
          { hm: '23:30', cpu_pct: 18.6, mem_pct: 55.8, mem_used_gb: 17.4, mem_total_gb: 31.1, gpu_pct: 14.0, vram_pct: 71.3, vram_used_gb: 11.36, vram_total_gb: 15.92, gpu_temp_c: 34 },
          { hm: '23:40', cpu_pct: 9.8, mem_pct: 54.9, mem_used_gb: 17.1, mem_total_gb: 31.1, gpu_pct: 2.0, vram_pct: 71.2, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 31 },
          { hm: '23:50', cpu_pct: 14.1, mem_pct: 55.3, mem_used_gb: 17.2, mem_total_gb: 31.1, gpu_pct: 4.0, vram_pct: 71.3, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 32 },
        ],
      },
      {
        id: 'cloud_server',
        sample_key: 'cloud_server',
        name: '云端中枢（cloud_server）',
        role: '数据库与静音护盾网关',
        spec_summary: 'Cloud Server · 16 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 6.2, mem_pct: 38.4, mem_used_gb: 8.6, mem_total_gb: 22.4, load_1m: 0.24 },
          { hm: '23:30', cpu_pct: 8.5, mem_pct: 38.9, mem_used_gb: 8.7, mem_total_gb: 22.4, load_1m: 0.31 },
          { hm: '23:40', cpu_pct: 5.1, mem_pct: 38.6, mem_used_gb: 8.6, mem_total_gb: 22.4, load_1m: 0.19 },
          { hm: '23:50', cpu_pct: 7.3, mem_pct: 39.1, mem_used_gb: 8.8, mem_total_gb: 22.4, load_1m: 0.27 },
        ],
      },
      {
        id: 'macbook',
        sample_key: 'macbook',
        name: '随身工坊（MacBook）',
        role: '多编码手与实时预览台',
        spec_summary: 'Laptop Workstation · 16 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 22.5, mem_pct: 68.0, mem_used_gb: 21.8, mem_total_gb: 32.0, load_1m: 2.8 },
          { hm: '23:30', cpu_pct: 34.1, mem_pct: 71.4, mem_used_gb: 22.8, mem_total_gb: 32.0, load_1m: 3.6 },
          { hm: '23:40', cpu_pct: 19.3, mem_pct: 69.2, mem_used_gb: 22.1, mem_total_gb: 32.0, load_1m: 2.4 },
          { hm: '23:50', cpu_pct: 25.0, mem_pct: 70.1, mem_used_gb: 22.4, mem_total_gb: 32.0, load_1m: 2.9 },
        ],
      },
      {
        id: 'workstation_4',
        sample_key: 'workstation_4',
        name: '家庭网关（workstation_3）',
        role: '模型配额巡检与音乐库',
        spec_summary: 'Home Node · 8 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 8.4, mem_pct: 62.5, mem_used_gb: 5.0, mem_total_gb: 8.0, load_1m: 1.1 },
          { hm: '23:30', cpu_pct: 11.2, mem_pct: 64.0, mem_used_gb: 5.1, mem_total_gb: 8.0, load_1m: 1.3 },
          { hm: '23:40', cpu_pct: 7.6, mem_pct: 63.1, mem_used_gb: 5.0, mem_total_gb: 8.0, load_1m: 1.0 },
          { hm: '23:50', cpu_pct: 9.1, mem_pct: 63.5, mem_used_gb: 5.1, mem_total_gb: 8.0, load_1m: 1.2 },
        ],
      },
    ],
    hands: [
      { id: 'claude-5h', name: 'Claude · ni…@example.com · 5 小时', quota_label: '剩余 78%', has_ratio: true, remaining_pct: 78, usage_pct: 22, tone: 'ok', healthy: true, outdated: false },
      { id: 'claude-week', name: 'Claude · ni…@example.com · 每周', quota_label: '剩余 34%', has_ratio: true, remaining_pct: 34, usage_pct: 66, tone: 'ok', healthy: true, outdated: false },
      { id: 'codex-5h', name: 'Codex (GPT) · ni…@example.com · 5 小时', quota_label: '剩余 3.4%', has_ratio: true, remaining_pct: 3.4, usage_pct: 97, tone: 'danger', healthy: false, outdated: false },
      { id: 'codex-week', name: 'Codex (GPT) · ni…@example.com · 每周', quota_label: '剩余 95%', has_ratio: true, remaining_pct: 95, usage_pct: 5, tone: 'ok', healthy: true, outdated: false },
    ],
    quota_sync: { ok: true, label: '和 HG 同步 · 3 分钟前' },
    shield_today: { muted: 16, archived: 5 },
  },
};

const FIXTURE_SANCTUARY_LIST = [
  {
    id: 1,
    slug: 'movie-scratch',
    kind: 'mini_tool',
    title: '待看电影刮刮卡',
    nijika_words: '为你准备的周末电影盲盒！用鼠标轻轻刮开银色涂层看看今晚看哪一部，想看哪部点一下就能直接告诉我~',
    version: 1,
    pinned: true,
    seen_at: null,
    user_heart: 1,
    code_html: `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
      body{margin:0;font-family:-apple-system,"PingFang SC",sans-serif;background:#FAF7F0;color:#1F1C19;display:grid;place-items:center;min-height:100vh;padding:12px 16px;box-sizing:border-box}
      .box{width:100%;max-width:436px;background:#FFF;border:1px solid rgba(40,30,20,.10);border-radius:16px;padding:18px 20px;box-shadow:0 8px 22px rgba(40,30,20,.05)}
      .eyebrow{display:inline-block;padding:3px 10px;border-radius:999px;background:#FEF3C7;color:#92400E;font-size:11.5px;font-weight:600;margin-bottom:8px}
      h2{margin:0 0 4px;font-size:18.5px;letter-spacing:-0.02em}
      p.sub{margin:0 0 12px;font-size:12.5px;color:#6B625A}
      .stage{position:relative;height:136px;border-radius:12px;background:linear-gradient(135deg,#FFFBEB,#FDE68A);display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;border:1px solid rgba(180,83,9,.16)}
      .m-title{font-size:22px;font-weight:700;margin-bottom:6px}
      .m-meta{font-size:13px;color:#6B625A;margin-bottom:8px}
      .m-tag{font-size:12px;padding:3px 10px;border-radius:99px;background:rgba(255,255,255,.75);color:#92400E;font-weight:600}
      canvas{position:absolute;inset:0;width:100%;height:100%;cursor:crosshair}
      .acts{display:flex;justify-content:space-between;align-items:center;margin-top:16px;gap:10px}
      button{border:0;border-radius:999px;padding:9px 16px;font:600 13px inherit;cursor:pointer}
      .b-sec{background:#EFECE7;color:#1F1C19}
      .b-pri{background:#B45309;color:#FFF}
    </style></head><body><div class="box">
      <span class="eyebrow">助手手作小礼物</span>
      <h2>周末待看电影刮刮卡</h2>
      <p class="sub">滑动鼠标刮开涂层，挑一部今晚配热茶看的电影吧</p>
      <div class="stage"><div class="m-title" id="t">利兹与青鸟</div><div class="m-meta" id="m">山田尚子 · 90 分钟 · 双簧管与长笛</div><span class="m-tag" id="g">安静细腻的光影杰作</span><canvas id="c"></canvas></div>
      <div class="acts"><button class="b-sec" id="next">换一张盲盒</button><button class="b-pri" id="tell">就看这部，告诉助手</button></div>
    </div><script>
      const M=[
        {t:'利兹与青鸟',m:'山田尚子 · 90 分钟 · 双簧管与长笛',g:'安静细腻的光影杰作'},
        {t:'言叶之庭',m:'新海诚 · 46 分钟 · 梅雨亭阁',g:'雨夜独处首选'},
        {t:'千年女优',m:'今敏 · 87 分钟 · 穿梭时空的奔跑',g:'分镜与配乐封神'},
        {t:'海街日记',m:'是枝裕和 · 127 分钟 · 镰仓四季梅酒',g:'温柔治愈日常'}
      ];
      let i=0;const c=document.getElementById('c'),x=c.getContext('2d');
      function paint(){c.width=c.offsetWidth||390;c.height=c.offsetHeight||168;x.globalCompositeOperation='source-over';x.fillStyle='#E6DEC8';x.fillRect(0,0,c.width,c.height);x.fillStyle='#5C534A';x.font='600 14px -apple-system,sans-serif';x.textAlign='center';x.fillText('按住轻刮揭开今日推荐',c.width/2,c.height/2+5);}
      function set(n){i=n%M.length;document.getElementById('t').textContent=M[i].t;document.getElementById('m').textContent=M[i].m;document.getElementById('g').textContent=M[i].g;paint();}
      let down=false;c.onpointerdown=e=>{down=true;scratch(e)};c.onpointermove=e=>{if(down)scratch(e)};window.onpointerup=()=>{down=false};
      function scratch(e){const r=c.getBoundingClientRect();x.globalCompositeOperation='destination-out';x.beginPath();x.arc(e.clientX-r.left,e.clientY-r.top,24,0,6.28);x.fill();}
      document.getElementById('next').onclick=()=>{set(i+1);parent.postMessage({type:'kv.set',key:'idx',value:String(i)},'*')};
      document.getElementById('tell').onclick=()=>{parent.postMessage({type:'talk.tell_nijika',text:'今晚我想看《'+M[i].t+'》，陪我聊聊这部吧！'},'*')};
      window.onmessage=ev=>{if(ev.data&&ev.data.type==='kv.get.result'&&ev.data.value!=null){const v=parseInt(ev.data.value,10);if(!isNaN(v))set(v)}};
      paint();parent.postMessage({type:'kv.get',key:'idx'},'*');
    </script></body></html>`,
  },
  {
    id: 2,
    slug: 'currency-calc',
    kind: 'mini_tool',
    title: '日淘与煤炉到手速算盘',
    nijika_words: '拍谷子和镜头前按两下就能算出含手续费与国际拼邮的实付人民币，再也不用临时切计算器啦！',
    version: 1,
    pinned: false,
    seen_at: null,
    user_heart: 0,
    code_html: `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
      body{margin:0;font-family:-apple-system,"PingFang SC",sans-serif;background:#FAF7F0;color:#1F1C19;display:grid;place-items:center;min-height:100vh;padding:20px;box-sizing:border-box}
      .box{width:100%;max-width:440px;background:#FFF;border:1px solid rgba(40,30,20,.12);border-radius:18px;padding:24px}
      h2{margin:0 0 14px;font-size:19px}
      label{display:block;font-size:12px;color:#6B625A;margin:10px 0 4px}
      input{width:100%;box-sizing:border-box;padding:9px 12px;border-radius:10px;border:1px solid #D9D3CB;background:#F7F5F2;font:600 15px inherit;font-variant-numeric:tabular-nums}
      .res{margin-top:16px;padding:14px;border-radius:12px;background:#FEF3C7;color:#78350F;display:flex;justify-content:space-between;align-items:baseline}
      .res strong{font-size:24px;font-variant-numeric:tabular-nums}
    </style></head><body><div class="box">
      <h2>日淘煤炉到手速算盘</h2>
      <label>煤炉标价（日元 ¥）</label><input id="jpy" type="number" value="12800">
      <label>实时参考汇率</label><input id="fx" type="number" step="0.0001" value="0.0471">
      <label>国际拼邮预估（人民币 RMB）</label><input id="ship" type="number" value="28">
      <div class="res"><span>预计到手总计</span><strong id="out">RMB 630.88</strong></div>
    </div><script>
      const calc=()=>{const j=Number(document.getElementById('jpy').value)||0,f=Number(document.getElementById('fx').value)||0.0471,s=Number(document.getElementById('ship').value)||0;document.getElementById('out').textContent='RMB '+(j*f+s).toFixed(2);};
      document.querySelectorAll('input').forEach(el=>el.addEventListener('input',calc));calc();
    </script></body></html>`,
  },
];

const FIXTURE_CURTAIN = {
  deliverable: FIXTURE_DESK.manifest.workshop_strip.items[0],
  events: [
    { id: 1, step: '创建独立工作副本 feat/fx-lock-banner', status: 'done', created_at: '14:12' },
    { id: 2, step: 'Cursor 完成锁汇阈值组件与样式编写', status: 'done', created_at: '14:14' },
    { id: 3, step: '运行关联测试集：14 项全部通过（0 失败）', status: 'done', created_at: '14:15' },
    { id: 4, step: 'Claude 独立复查通过：交互清晰，未触碰资金入账表', status: 'done', created_at: '14:16' },
    { id: 5, step: '受控实时预览槽已就绪，等你点按体验', status: 'ready', created_at: '14:16' },
  ],
  diff: `--- a/mercari_web/fx_banner.js\n+++ b/mercari_web/fx_banner.js\n@@ -12,4 +12,19 @@ export function renderFxBanner(rate, threshold = 0.0475) {\n+  if (rate <= threshold) {\n+    return createLockAlert({\n+      title: \`当前汇率 \${rate.toFixed(4)} 已入好价区间\`,\n+      cta: '查看 2 件蹲守待拍清单'\n+    });\n+  }\n   return null;\n }`,
};

const FIXTURE_SEARCH_ITEMS = [
  { id: 'seminar-1108', kind: 'mail', kindLabel: '信件原件', title: '【示例大学】11月19日ゼミ発表順・プロジェクター確認', subtitle: '干事 示例联系人 · 请于周四前确认发表题目与连接线需求', at: '11/08 16:20' },
  { id: 'tx-1105', kind: 'personal_finance', kindLabel: '个人账目', title: '示例街区 Flash Disc Ranch 黑胶两张', subtitle: '个人生活账 · 研究书刊与黑胶 · ¥8,900', at: '11/05 19:15' },
  { id: 'mc-batch-18', kind: 'mercari', kindLabel: '煤炉单据', title: '本周已收货落袋结算批次（18 单）', subtitle: '煤炉经营台 · 扣除国际运费与手续费净入 +¥142,800', at: '11/12 08:30' },
  { id: 'shield-today', kind: 'shield', kindLabel: '静音护盾', title: '今日静默归档的 16 条通知明细', subtitle: '含促销邮件 11 封、构建通知 3 条、账单自动入账 2 笔', at: '今日实时' },
  // 全局搜索也搜对话、日程、日记和经历、决定（docs/ux-ledger.md F15）
  { id: '41', kind: 'chat_thread', kindLabel: '对话', title: '组会发表的准备', subtitle: '…周四组会要讲的那几页', at: '2026-11-10T12:00:00+00:00' },
  { id: 'acct/primary/ev-zemi', kind: 'calendar_event', kindLabel: '日程', title: '研究室组会', subtitle: '日程 · 2026-11-19 14:00 · A 号楼', at: '2026-11-19T05:00:00+00:00', date: '2026-11-19' },
  { id: '7', kind: 'life_event', kindLabel: '经历', title: '第一次去组会发表', subtitle: '经历 · 2026-10-20', at: '2026-10-20', date: '2026-10-20' },
  { id: '3324', kind: 'decision', kindLabel: '决定', title: '画桌名字叫「画桌」', subtitle: '决定 · 箱庭 · 2026-11-16', at: '2026-11-16' },
];

// ============================================================================
// 8. 全景个人日历与双向同步（Panoramic Calendar + CalDAV / Google Sync）
// ============================================================================
const WEEKDAY_NAMES_CN = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function isLeapIsoYear(y) {
  return (y % 4 === 0 && y % 100 !== 0) || (y % 400 === 0);
}

function daysInIsoMonth(y, m) {
  if (m === 2) return isLeapIsoYear(y) ? 29 : 28;
  return [4, 6, 9, 11].includes(m) ? 30 : 31;
}

/** 用与地理位置无关的纯日历类型（Temporal.PlainYearMonth 优先）偏移月份，绝不用 Date 瞬时值防跨时区漂移。 */
export function shiftCalendarMonth(ymStr, deltaMonths) {
  const m = String(ymStr || '').match(/^(\d{4})-(\d{2})$/);
  if (!m) return ymStr;
  const year = Number(m[1]);
  const month = Number(m[2]);
  if (typeof globalThis.Temporal !== 'undefined' && globalThis.Temporal.PlainYearMonth) {
    const ym = globalThis.Temporal.PlainYearMonth.from({ year, month, calendar: 'iso8601' });
    const next = ym.add({ months: deltaMonths });
    return `${String(next.year).padStart(4, '0')}-${String(next.month).padStart(2, '0')}`;
  }
  const total = (year * 12 + (month - 1)) + deltaMonths;
  const ny = Math.floor(total / 12);
  const nm = (((total % 12) + 12) % 12) + 1;
  return `${String(ny).padStart(4, '0')}-${String(nm).padStart(2, '0')}`;
}

export function addPlainDays(isoDate, deltaDays) {
  const m = String(isoDate || '').match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return isoDate;
  if (typeof globalThis.Temporal !== 'undefined' && globalThis.Temporal.PlainDate) {
    return globalThis.Temporal.PlainDate.from(isoDate).add({ days: deltaDays }).toString();
  }
  let y = Number(m[1]);
  let mo = Number(m[2]);
  let d = Number(m[3]) + deltaDays;
  while (d > daysInIsoMonth(y, mo)) {
    d -= daysInIsoMonth(y, mo);
    mo += 1;
    if (mo > 12) { mo = 1; y += 1; }
  }
  while (d < 1) {
    mo -= 1;
    if (mo < 1) { mo = 12; y -= 1; }
    d += daysInIsoMonth(y, mo);
  }
  return `${String(y).padStart(4, '0')}-${String(mo).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
}

/** Sakamoto 纯整数星期算法：0=周一 .. 6=周日，零时区转换风险。 */
function isoWeekdayMon0(isoDate) {
  const m = String(isoDate || '').match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return 0;
  if (typeof globalThis.Temporal !== 'undefined' && globalThis.Temporal.PlainDate) {
    return globalThis.Temporal.PlainDate.from(isoDate).dayOfWeek - 1;
  }
  let y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const t = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
  if (mo < 3) y -= 1;
  const sun0 = (y + Math.floor(y / 4) - Math.floor(y / 100) + Math.floor(y / 400) + t[mo - 1] + d) % 7;
  return (sun0 + 6) % 7;
}

const FIXTURE_CAL_STATE = {
  today: '2026-11-14',
  tokenReady: true,
  token: 'hkcal_fixture_demo_8x92kLpQ',
  events: [
    {
      id: 'me@example.com/primary/ev-semi', uid: 'ev-semi@example.com', title: '示例大学 ゼミ发表彩排',
      location: '示例校区 A 号楼 4F', description: '核对 15 分钟声学模型幻灯与投影转接线', date: '2026-11-14', end_date: '2026-11-14',
      start_time: '15:00', end_time: '16:30', all_day: false, source_kind: 'gcal',
      source_label: 'Google 日历', account: 'me@example.com', organizer_self: true, link: '', sync_state: 'synced',
    },
    {
      id: 'caldav/default/ev-dentist', uid: 'apple-dentist-01', title: '高田马场 齿科定期洗牙',
      location: '站前诊所 3F', description: '带健康保险证', date: '2026-11-16', end_date: '2026-11-16',
      start_time: '10:30', end_time: '11:30', all_day: false, source_kind: 'caldav',
      source_label: 'Apple 日历', account: 'caldav', organizer_self: true, link: '', sync_state: 'synced',
    },
    {
      id: 'local/hakoniwa/ev-shimokita', uid: 'hk-shimokita', title: '示例街区 示例场地 现场演出',
      location: '示例街区南口', description: '18:30 入场，提前换零钱买饮品券', date: '2026-11-20', end_date: '2026-11-20',
      start_time: '19:00', end_time: '21:30', all_day: false, source_kind: 'local',
      source_label: '箱庭日程', account: 'local', organizer_self: true, link: '', sync_state: 'synced',
    },
  ],
  txs: [
    { id: 101, on_date: '2026-11-10', direction: '支出', amount: 3420, currency: 'JPY', category: '学业科研', merchant: '示例大学生协书店', book: '个人收支', owner: '个人', note: '语音信号处理参考书' },
    { id: 102, on_date: '2026-11-12', direction: '支出', amount: 1250, currency: 'JPY', category: '餐饮', merchant: '示例街区 喫茶店', book: '个人收支', owner: '个人', note: '奶油苏打与手冲咖啡' },
    { id: 103, on_date: '2026-11-12', direction: '支出', amount: 980, currency: 'JPY', category: '交通', merchant: 'Suica 通勤', book: '个人收支', owner: '个人', note: '' },
    { id: 104, on_date: '2026-11-14', direction: '支出', amount: 640, currency: 'JPY', category: '餐饮', merchant: '生协咖啡角', book: '个人收支', owner: '个人', note: '冰美式与三明治' },
  ],
};

function buildFixturePanoramicCalendar({ month = '', selected = '' } = {}) {
  const todayIso = FIXTURE_CAL_STATE.today;
  const ym = /^\d{4}-\d{2}$/.test(month) ? month : todayIso.slice(0, 7);
  const [yStr, mStr] = ym.split('-');
  const year = Number(yStr);
  const monthNum = Number(mStr);
  const firstIso = `${ym}-01`;
  const gridStart = addPlainDays(firstIso, -isoWeekdayMon0(firstIso));
  const selectedIso = /^\d{4}-\d{2}-\d{2}$/.test(selected)
    ? selected
    : (todayIso.startsWith(ym) ? todayIso : firstIso);

  const staticMarkers = {
    [`${ym}-15`]: [{ id: 'sub:claude', kind: 'subscription', badge: '订阅续费', title: 'Anthropic 续费', subtitle: 'Claude Max · $200', amount_text: '$200' }],
    [`${ym}-18`]: [{ id: 'goal:paper', kind: 'todo', badge: '目标截止', title: '声学实验对比章节定稿', subtitle: '学业 · 进度 75%', amount_text: '' }],
    [`${ym}-24`]: [{ id: 'doc:zairyu', kind: 'expiry', badge: '证件到期', title: '研究经费报销单截止', subtitle: '个人 · 证件与合同', amount_text: '' }],
    [`${ym}-29`]: [{ id: 'bday:ryo', kind: 'birthday', badge: '生日', title: '示例联系人前辈 生日', subtitle: '研究室同门', amount_text: '' }],
  };
  const pastExpenses = {};
  for (const t of FIXTURE_CAL_STATE.txs) {
    if (t.void_reason) continue;
    const slot = (pastExpenses[t.on_date] ||= { exp: 0, cnt: 0, items: [] });
    const sign = t.direction === '收入' ? '+' : '-';
    if (t.direction !== '收入') slot.exp += Number(t.amount) || 0;
    slot.cnt += 1;
    slot.items.push({ ...t, amount_text: `${sign}¥${Math.round(Number(t.amount) || 0).toLocaleString('en-US')}` });
  }

  const evByDay = (iso) => FIXTURE_CAL_STATE.events
    .filter((e) => e.date <= iso && (e.end_date || e.date) >= iso)
    .sort((a, b) => (b.all_day - a.all_day) || (a.start_time || '').localeCompare(b.start_time || ''));

  const cells = [];
  for (let i = 0; i < 42; i += 1) {
    const iso = addPlainDays(gridStart, i);
    const wd = isoWeekdayMon0(iso);
    const tx = pastExpenses[iso];
    cells.push({
      date: iso,
      day: Number(iso.slice(8, 10)),
      in_month: iso.slice(0, 7) === ym,
      is_today: iso === todayIso,
      is_past: iso < todayIso,
      is_weekend: wd >= 5,
      weekday: wd,
      events: evByDay(iso),
      markers: staticMarkers[iso] || [],
      expense_jpy: tx ? tx.exp : 0,
      tx_count: tx ? tx.cnt : 0,
      has_traces: iso === '2026-11-12' || iso === '2026-11-14',
      trace_counts: iso === '2026-11-12' ? { journal: 1 } : {},
    });
  }

  const selWd = isoWeekdayMon0(selectedIso);
  const selTx = pastExpenses[selectedIso] || { exp: 0, cnt: 0, items: [] };
  const selected_detail = {
    date: selectedIso,
    weekday_label: WEEKDAY_NAMES_CN[selWd],
    rel_label: selectedIso === todayIso ? '今天' : WEEKDAY_NAMES_CN[selWd],
    is_today: selectedIso === todayIso,
    is_past: selectedIso < todayIso,
    events: evByDay(selectedIso),
    markers: staticMarkers[selectedIso] || [],
    finance: {
      expense_jpy: selTx.exp,
      income_jpy: 0,
      expense_text: selTx.exp ? `¥${selTx.exp.toLocaleString('ja-JP')}` : '',
      income_text: '',
      items: selTx.items,
    },
    traces: {
      life_events: selectedIso === '2026-11-12'
        ? [{ id: 1, title: '跑通声学特征基线实验', kind: '学业', place: 'A 号楼研究室', people: '', detail: '信噪比提升 1.8dB' }]
        : [],
      journal: selectedIso === '2026-11-12'
        ? [{ id: 1, mood: 4, body: '傍晚从示例校区散步回高田马场，秋风很清爽。', tags: '日常' }]
        : [],
      recordings_count: selectedIso === '2026-11-14' ? 2 : 0,
      recordings_flagged: 0,
    },
  };

  const agenda_7d = [];
  for (let i = 0; i < 7; i += 1) {
    const iso = addPlainDays(todayIso, i);
    const wd = isoWeekdayMon0(iso);
    agenda_7d.push({
      date: iso,
      weekday_label: WEEKDAY_NAMES_CN[wd],
      rel_label: i === 0 ? '今天' : (i === 1 ? '明天' : (i === 2 ? '后天' : WEEKDAY_NAMES_CN[wd])),
      is_today: i === 0,
      events: evByDay(iso),
      markers: staticMarkers[iso] || [],
    });
  }

  return {
    ok: true,
    today: todayIso,
    month: ym,
    year,
    month_num: monthNum,
    selected_date: selectedIso,
    cells,
    selected_detail,
    agenda_7d,
    undated_subscriptions: [
      { service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', amount_text: '¥8,470' },
      { service: '谷歌 20X Ultra', plan: '', amount: 420, currency: 'CNY', period: 'month', amount_text: 'RMB 420' },
    ],
    sync: {
      google: {
        connected: true,
        writable: true,
        last_sync: '2026-11-14T01:40:00+09:00',
        stale: false,
        pending_count: 0,
        accounts: [{ email: 'me@example.com', calendar: true, calendar_write: true, needs_reauth: false, error: '' }],
        readonly_accounts: [],
        missing_accounts: [],
        reauth_path: '/#/settings?tab=mail',
      },
      caldav: {
        enabled: true,
        token_ready: FIXTURE_CAL_STATE.tokenReady,
        token_masked: 'hkcal_fix…LpQ',
        server_host: location.host,
        server_url: `${location.origin}/dav/calendar/`,
        principal_url: `${location.origin}/dav/calendar/principal/`,
        calendar_url: `${location.origin}/dav/calendar/calendars/default/`,
        username: 'owner',
      },
    },
  };
}

export async function fetchPanoramicCalendar({ month = '', selected = '' } = {}) {
  if (isFixtureMode()) return buildFixturePanoramicCalendar({ month, selected });
  const qs = new URLSearchParams();
  if (month) qs.set('month', month);
  if (selected) qs.set('selected', selected);
  const qStr = qs.toString();
  return api(`/api/space/calendar${qStr ? `?${qStr}` : ''}`);
}

function fixtureClock(payload) {
  const start = String(payload.start_time || '').trim();
  const allDay = Boolean(payload.all_day) || !start;
  return {
    all_day: allDay,
    start_time: allDay ? '' : start,
    end_time: allDay ? '' : String(payload.end_time || '').trim(),
  };
}

function fixtureRejectGoogle(id) {
  const ev = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
  if (ev && ev.source_kind === 'gcal') {
    throw new Error('从谷歌日历同步来的日程不能在这里改或删');
  }
}

// 重复日程（和后端 calendar_hub.repeat_dates 同一个算法）：从 start 起排到 until（含），最多 cap 次；每月没有那一天的月份跳过
export const REPEAT_RULES = { daily: '每天', weekly: '每周', biweekly: '每两周', monthly: '每月' };
export const REPEAT_MAX = 30;
export function repeatDates(startISO, rule, untilISO, cap = REPEAT_MAX) {
  const out = [];
  if (!REPEAT_RULES[rule] || !startISO || !untilISO || untilISO < startISO) return out;
  const [sy, sm, sd] = startISO.split('-').map(Number);
  const iso = (y, m, d) => `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
  if (rule === 'monthly') {
    let y = sy, m = sm;
    while (out.length < cap) {
      const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
      if (sd <= last) {
        const d = iso(y, m, sd);
        if (d > untilISO) break;
        out.push(d);
      }
      m += 1;
      if (m > 12) { y += 1; m = 1; }
      if (iso(y, m, 1) > untilISO) break;
    }
    return out;
  }
  const step = { daily: 1, weekly: 7, biweekly: 14 }[rule];
  const t = new Date(Date.UTC(sy, sm - 1, sd));
  while (out.length < cap) {
    const d = t.toISOString().slice(0, 10);
    if (d > untilISO) break;
    out.push(d);
    t.setUTCDate(t.getUTCDate() + step);
  }
  return out;
}
const isoShift = (dateISO, days) => {
  const [y, m, d] = dateISO.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
};
const isoDiff = (a, b) => Math.round((Date.parse(`${a}T00:00:00Z`) - Date.parse(`${b}T00:00:00Z`)) / 86400000);
/** 改 / 删作用到哪几条（夹具里用；真接口由后端判） */
function fixtureSeriesTargets(ev, scope) {
  if (!ev?.series || scope === 'one' || !scope) return ev ? [ev] : [];
  return FIXTURE_CAL_STATE.events.filter((e) => e.series?.id === ev.series.id && (scope === 'all' || e.date >= ev.date));
}

export async function createCalendarEvent(payload) {
  if (isFixtureMode()) {
    const rule = payload.repeat?.rule;
    const days = rule && rule !== 'none' ? repeatDates(payload.date, rule, payload.repeat.until) : [];
    if (days.length > 1) {
      const series = { id: `fx-s${Date.now()}`, rule, label: REPEAT_RULES[rule] };
      const made = days.map((d, i) => {
        const shift = isoDiff(d, payload.date);
        return { ...fixtureEvent({ ...payload, date: d, end_date: isoShift(payload.end_date || payload.date, shift) }, `${Date.now()}-${i}`), series };
      });
      FIXTURE_CAL_STATE.events.push(...made);
      return { ok: true, event: { ...made[0], series_count: made.length }, sync_result: 'synced' };
    }
    const ev = fixtureEvent(payload, String(Date.now()));
    FIXTURE_CAL_STATE.events.push(ev);
    return { ok: true, event: ev, sync_result: 'synced' };
  }
  return post('/api/space/calendar/events', payload);
}

function fixtureEvent(payload, key) {
  const id = `local/hakoniwa/fx-${key}`;
  const clock = fixtureClock(payload);
  const ev = {
    id,
    uid: id,
    title: String(payload.title || '').trim() || '（无标题）',
    location: String(payload.location || '').trim(),
    description: String(payload.description || '').trim(),
    date: payload.date,
    end_date: payload.end_date || payload.date,
    start_time: clock.start_time,
    end_time: clock.end_time,
    all_day: clock.all_day,
    source_kind: 'local',
    source_label: '箱庭日程',
    account: 'local',
    organizer_self: true,
    link: '',
    sync_state: payload.sync_target === 'local' ? 'local_only' : 'synced',
  };
  return ev;
}

export async function updateCalendarEvent(id, payload) {
  if (isFixtureMode()) {
    fixtureRejectGoogle(id);
    const cur = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
    if (cur) {
      const clock = fixtureClock(payload);
      const shift = payload.date ? isoDiff(payload.date, cur.date) : 0;
      for (const t of fixtureSeriesTargets(cur, payload.scope)) {
        const idx = FIXTURE_CAL_STATE.events.indexOf(t);
        const date = t.id === id ? (payload.date || t.date) : isoShift(t.date, shift);
        FIXTURE_CAL_STATE.events[idx] = {
          ...t,
          title: String(payload.title || '').trim() || t.title,
          location: String(payload.location ?? ''),
          description: String(payload.description ?? ''),
          date,
          end_date: t.id === id ? (payload.end_date || payload.date || t.date) : date,
          all_day: clock.all_day,
          start_time: clock.start_time,
          end_time: clock.end_time,
        };
      }
      return { ok: true, event: FIXTURE_CAL_STATE.events.find((e) => e.id === id), sync_result: 'synced' };
    }
    throw new Error('找不到那条日程');
  }
  return api('/api/space/calendar/events', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...payload, id }),
  });
}

/** scope：one 只这一次 / following 这一次和以后的 / all 整串（不是一串里的只看 one） */
export async function deleteCalendarEvent(id, { scope = 'one' } = {}) {
  if (isFixtureMode()) {
    fixtureRejectGoogle(id);
    const cur = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
    const drop = new Set(fixtureSeriesTargets(cur, scope).map((e) => e.id));
    FIXTURE_CAL_STATE.events = FIXTURE_CAL_STATE.events.filter((e) => !drop.has(e.id));
    return { ok: true, deleted: id, count: drop.size };
  }
  return api(`/api/space/calendar/events?id=${encodeURIComponent(id)}&scope=${encodeURIComponent(scope)}`, { method: 'DELETE' });
}

export async function triggerCalendarSync() {
  if (isFixtureMode()) return { ok: true, result: { 'me@example.com': { pushed: 0, new: 0, updated: 0 } } };
  return post('/api/space/calendar/sync', {});
}

export async function requestCaldavToken({ rotate = false } = {}) {
  if (isFixtureMode()) {
    if (rotate) FIXTURE_CAL_STATE.token = `hkcal_rotated_${Date.now().toString(36)}`;
    FIXTURE_CAL_STATE.tokenReady = true;
    return {
      ok: true,
      token: FIXTURE_CAL_STATE.token,
      server_host: location.host,
      server_url: `${location.origin}/dav/calendar/`,
      username: 'owner',
    };
  }
  return post('/api/space/calendar/caldav-token', { rotate });
}

// ============================================================================
// 复盘模块（一日复盘 + 录音复盘，2026-11-14）
// ============================================================================

const FIXTURE_REVIEW_STATE = {
  nextButlerId: 901,
  butlerItems: new Map(),
  dailyApplied: {},
  people: [
    { id: 11, name: '导师', relation: '示例大学指导教授' },
    { id: 12, name: '田中健太', relation: '研究室前辈' },
  ],
  // 声纹确认页：两个还没认的声音（一个像认过的人），三个认过的
  voices: [
    {
      id: 12, code: '声纹 12', kind: 'unknown', pending: true, name: '', person_id: null,
      seconds: 4741, sentences: 1075, days: ['11-10', '11-11'], suggest: null,
      clips: [
        { chunk: 'fanear:fx-a', seq: 14, seconds: 6.2, at: '11-10 19:32', text: '这个事情我觉得还是得先把账算清楚，不然后面没法谈。' },
        { chunk: 'fanear:fx-b', seq: 40, seconds: 8.0, at: '11-10 21:05', text: '上次他们报的那个价，其实是含税的。' },
        { chunk: 'fanear:fx-c', seq: 7, seconds: 5.1, at: '11-11 12:48', text: '行，那就下周三之前给我一个准话。' },
      ],
    },
    {
      id: 13, code: '声纹 13', kind: 'unknown', pending: true, name: '', person_id: null,
      seconds: 1300, sentences: 338, days: ['11-14'],
      suggest: { as: 'person', person_id: 11, name: '导师', score: 0.66 },
      clips: [
        { chunk: 'fanear:fx-d', seq: 3, seconds: 7.4, at: '11-14 15:12', text: '采样率这边先统一成 48k，再看混响的影响。' },
        { chunk: 'fanear:fx-d', seq: 55, seconds: 4.6, at: '11-14 15:31', text: '消融表要在发表前一周给我。' },
      ],
    },
    { id: 3, code: '声纹 3', kind: 'self', pending: false, name: '我', person_id: null, seconds: 5100, sentences: 1851, days: ['11-08', '11-14'], suggest: null, clips: [] },
    { id: 4, code: '声纹 4', kind: 'person', pending: false, name: '田中健太', person_id: 12, seconds: 7370, sentences: 1779, days: ['11-10', '11-14'], suggest: null,
      clips: [{ chunk: 'fanear:fx-e', seq: 9, seconds: 6.0, at: '11-10 20:01', text: '基线我昨天又跑了一遍，结果差不多。' }] },
    { id: 1, code: '声纹 1', kind: 'nonspeech', pending: false, name: '环境声', person_id: null, seconds: 9180, sentences: 92, days: ['11-09'], suggest: null, clips: [] },
  ],
  sessions: [
    {
      id: 101,
      session_key: '2026-11-14:rec-seminar-01',
      on_date: '2026-11-14',
      started_at: '2026-11-14T15:10:00+09:00',
      ended_at: '2026-11-14T15:48:00+09:00',
      start_time: '15:10',
      end_time: '15:48',
      duration_minutes: 38,
      offset_pct: 46.53,
      span_pct: 2.64,
      session_kind: 'substantive',
      chunk_count: 2,
      char_count: 682,
      flagged: true,
      ja_ratio: 0.64,
      ja_active: true,
      place: '示例校区 A 号楼研究室',
      title: '示例大学ゼミ・声学基线与采样率核对',
      review_state: 'ready',
      analysis_source: 'llm_verified',
      lead_conclusion: '中间发表定在 11 月 26 日，需补齐 48kHz 双通道混响消融表后再定稿。',
      promise_count: 2,
      gap_count: 2,
      speaker_map: { 说话人A: { name: '导师', person_id: 11, is_self: false } },
      applied_items: {},
      speakers: [
        { raw_speaker: '我', speaker_label: '我', person_id: null, is_self: true },
        { raw_speaker: '说话人A', speaker_label: '导师', person_id: 11, is_self: false },
      ],
      speaker_stats: [
        { speaker_label: '导师', raw_speaker: '说话人A', is_self: false, person_id: 11, turn_count: 3, char_count: 142, share_pct: 52 },
        { speaker_label: '我', raw_speaker: '我', is_self: true, person_id: null, turn_count: 3, char_count: 131, share_pct: 48 },
      ],
      chapters: [
        { index: 1, chunk_id: 'rec-zemi-01a', start_time: '15:10', end_time: '15:28', label: '15:10–15:28', turn_idx: 0, flagged: true },
        { index: 2, chunk_id: 'rec-zemi-01b', start_time: '15:30', end_time: '15:48', label: '15:30–15:48', turn_idx: 4, flagged: false },
      ],
      turns: [
        {
          idx: 0,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:10',
          flagged: false,
          text: 'あの、えっと、先週からノイズ除去のパラメータをいろいろ試してみたんですけど、まだちょっと整理しきれていなくて……',
        },
        {
          idx: 1,
          raw_speaker: '说话人A',
          speaker_label: '导师',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:14',
          flagged: false,
          text: 'まず結論から言うと、16kHz の単一チャネルでは中間発表の比較として弱いので、最初から 48kHz の2チャネル収録で統一すべきだったね。',
          clean_tidy: '結論から言うと、16kHz の単一チャネルでは中間発表の比較として弱い。48kHz の2チャネル収録に統一すべきだった。',
        },
        {
          idx: 2,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:19',
          flagged: true,
          text: 'あ、なるほど。私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
        },
        {
          idx: 3,
          raw_speaker: '说话人A',
          speaker_label: '导师',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:26',
          flagged: true,
          text: '日曜は無理しなくていいよ。水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
        },
        {
          idx: 4,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:33',
          flagged: false,
          text: '承知しました。ところで評価用の実環境ノイズデータセットは、研究室の共有NASにある最新版を使えばよろしいでしょうか。',
          clean_tidy: '承知しました。評価用の実環境ノイズデータセットは、研究室の共有NASにある最新版を使えばよろしいでしょうか。',
        },
        {
          idx: 5,
          raw_speaker: '说话人A',
          speaker_label: '导师',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:41',
          flagged: false,
          started_at: '2026-11-14T15:41:02+09:00',
          ended_at: '2026-11-14T15:41:20+09:00',
          text: 'うん、田中くんが先週アップしたフォルダを使って。11月26日の中間発表はスライド12枚以内で構成を固めよう。',
        },
        {
          idx: 6,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:42',
          flagged: false,
          text: 'はい、はい。',
          clean_filler: true,      // 整行只是应声：「整理后」里收起，「全部原话」里还在
        },
        {
          idx: 7,
          raw_speaker: '说话人A',
          speaker_label: '导师',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:42',
          flagged: false,
          started_at: '2026-11-14T15:42:05+09:00',      // 同一个人一分半钟内接着说：「整理后」里并成一段
          ended_at: '2026-11-14T15:42:12+09:00',
          text: 'じゃあ、今日はここまでにしよう。',
        },
      ],
      clean: { ready: true, source: 'llm_clean', usable_summary: '', kept_count: 8, dropped_count: 0, tidy_ready: true, filler_count: 1 },
      analysis: {
        source: 'llm_verified',
        ja_active: true,
        dropped_hallucinated_anchors: 0,
        history_refs_checked: 3,
        conclusions: [
          {
            text: '11 月 26 日中间发表定在 12 页以内，需补测 48kHz 双通道混响对比。',
            quote_anchor: '11月26日の中間発表はスライド12枚以内で構成を固めよう。',
            turn_idx: 5,
            similarity: 1.0,
          },
          {
            text: '周三上午前只需先交混响时间对比表，无需在周日前重跑全量实验。',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
            turn_idx: 3,
            similarity: 1.0,
          },
          {
            text: '16kHz 基线信噪比已提升 1.8dB，评估统一改用田中上周上传的共享 NAS 数据集。',
            quote_anchor: '私の実験の結果は SNR が 1.8dB 上がりました',
            turn_idx: 2,
            similarity: 0.96,
          },
        ],
        four_dimensions: {
          my_expression: {
            conclusion_first: {
              verdict: '开场连续铺垫试错过程且带犹豫词，迟迟没先亮出「SNR 提升 1.8dB」的核心结果，导致直接被教授打断追问结论。',
              opening_rewrite: '結論から申し上げますと、現行の16kHz条件でSNRが1.8dB改善しました。本日は次の比較軸についてご相談したいです。',
              quote_anchor: '先週からノイズ除去のパラメータをいろいろ試してみたんですけど、まだちょっと整理しきれていなくて',
              turn_idx: 0,
            },
            hedging_and_fillers: [
              {
                issue: '「あの、えっと」「まだちょっと整理しきれていなくて」先自我削弱可信度',
                better: '删去铺垫词，直接报已完成指标与未决卡点',
                quote_anchor: 'あの、えっと、先週からノイズ除去のパラメータをいろいろ試してみたんですけど',
                turn_idx: 0,
              },
            ],
            ja_corrections: [
              {
                item_key: 'ja_expr_0_8a91f2',
                original: '私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                hint: '研究汇报里少用生硬的「私の実験の結果は…上がりました」，想想怎么用「今回の検証では」搭「向上する / 改善が見られる」和「お送りいたします」？',
                natural_ja: '今回の検証では SNR が 1.8dB 向上しました。48kHz での再測定結果も日曜までにとりまとめてお送りいたします。',
                why: '学术ゼミ汇报用「今回の検証では〜向上しました」更客观洗练；对指导教授交材料用「とりまとめてお送りいたします」分寸更稳。',
                quote_anchor: '私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                turn_idx: 2,
              },
            ],
          },
          my_gaps: {
            items: [
              {
                item_key: 'my_gap_0_3c18b4',
                category: '过度承诺与漏追问',
                point: '被指出采样率问题后脱口承诺「周日前全部重跑完」，既高估周末算力排期，也没当场确认共享 NAS 新数据集的具体路径与噪声标注格式。',
                remedy: '顺着教授给的台阶收缩到周三中午前只交混响分档对比表，并立即向田中确认 NAS 目录。',
                followup_draft: '田中さん、お疲れ様です。先ほど导师から伺った共有NASの最新ノイズデータセットについて、格納パスと推奨の分割条件を教えていただけますでしょうか。',
                quote_anchor: '48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                turn_idx: 2,
              },
            ],
          },
          counterparty_gaps: {
            items: [
              {
                item_key: 'cp_gap_0_7f40d1',
                category: '跨期前后矛盾',
                speaker: '导师',
                person_id: 11,
                point: '今天称「从一开始就该统一用 48kHz 双通道」，但与 10 月下旬面谈时明确拍板的口风不一致，后续重要实验口径需留邮件文字确认。',
                quote_anchor: '最初から 48kHz の2チャネル収録で統一すべきだったね。',
                turn_idx: 1,
                history_ref: 'interaction:18',
                history_label: '10月28日 见面记录（导师）',
                history_excerpt: '面谈确认中间发表前先固定 16kHz 单声道基线即可，暂不扩双麦克风阵列以免分散精力。',
              },
            ],
          },
          info_analysis: {
            facts: [
              {
                item_key: 'fact_0_51be09',
                text: '中间发表定于 11 月 26 日，幻灯片上限 12 页，实验评测改接田中上周上传的 NAS 数据集。',
                domain: '目标',
                quote_anchor: '11月26日の中間発表はスライド12枚以内で構成を固めよう。',
                turn_idx: 5,
              },
            ],
            verify: [
              {
                item_key: 'verify_0_92cd11',
                text: '核实共享 NAS 里田中上传的数据集是否本身包含 48kHz 双通道原始波形。',
                quote_anchor: '田中くんが先週アップしたフォルダを使って。',
                turn_idx: 5,
              },
            ],
            subtext: [
              {
                text: '教授并非要推翻现有降噪算法，而是担心中间发表时被其他老师挑剔全频段听感指标，重点在补一张混响梯度表即可过关。',
                quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば',
                turn_idx: 3,
              },
            ],
            delta: {
              score: 'high',
              summary: '高增量：把盲目「周末重跑全量实验」收敛为「周三前只交混响时间对比表」，并锁定了 11/26 发表页数上限与批改死线。',
            },
          },
        },
        promises: [
          {
            item_key: 'promise_0_a19d22',
            direction: '我答应的',
            what: '周三上午前邮件提交 48kHz 混响时间分档对比表',
            due: '2026-11-18',
            person_id: 11,
            speaker: '我',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば',
            turn_idx: 3,
          },
          {
            item_key: 'promise_1_b28e33',
            direction: '对方答应的',
            what: '周四内批改返回混响对比表与发表框架意见',
            due: '2026-11-19',
            person_id: 11,
            speaker: '导师',
            quote_anchor: '木曜に私が添削して返すから。',
            turn_idx: 3,
          },
        ],
        people_increments: [
          {
            item_key: 'person_inc_0_c37f44',
            person_id: 11,
            person_name: '导师',
            kind: '见面',
            summary: 'A 号楼ゼミ个别相谈：拍板 11/26 中间发表限 12 页，周三交 48kHz 混响对比表、周四批改返还。',
            note_append: '看重结论先行与高采样率对比表，实验口径变更建议邮件留痕确认。',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
            turn_idx: 3,
          },
        ],
      },
    },
    {
      id: 102,
      session_key: '2026-11-14:rec-monologue-02',
      on_date: '2026-11-14',
      started_at: '2026-11-14T18:22:00+09:00',
      ended_at: '2026-11-14T18:36:00+09:00',
      start_time: '18:22',
      end_time: '18:36',
      duration_minutes: 14,
      offset_pct: 59.86,
      span_pct: 0.97,
      session_kind: 'monologue',
      chunk_count: 1,
      char_count: 218,
      flagged: false,
      ja_ratio: 0.08,
      ja_active: false,
      place: '示例河岸步道',
      title: '散步独白 · 复盘模块双栏布局灵感',
      review_state: 'pending',
      analysis_source: 'deterministic',
      lead_conclusion: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框。',
      promise_count: 0,
      gap_count: 0,
      speaker_map: {},
      applied_items: {},
      speakers: [
        { raw_speaker: '我', speaker_label: '我', person_id: null, is_self: true },
      ],
      speaker_stats: [
        { speaker_label: '我', raw_speaker: '我', is_self: true, person_id: null, turn_count: 2, char_count: 96, share_pct: 100 },
      ],
      chapters: [],
      turns: [
        {
          idx: 0,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '18:22',
          flagged: true,
          text: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框，点左边的漏洞右边直接滚到那句原话。',
        },
        {
          idx: 1,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '18:29',
          flagged: false,
          text: '一日复盘里的个人花销必须跟煤炉公司经营账彻底隔开，不然进货款一混进来当天的生活支出就没法看了。',
        },
      ],
      analysis: {
        source: 'deterministic',
        ja_active: false,
        conclusions: [
          {
            text: '复盘页右栏采用音栖歌词流式高亮锚点句，点击左侧点评平滑滚动定位原话。',
            quote_anchor: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框',
            turn_idx: 0,
            similarity: 1.0,
          },
        ],
        four_dimensions: {
          my_expression: { conclusion_first: null, hedging_and_fillers: [], ja_corrections: [] },
          my_gaps: { items: [] },
          counterparty_gaps: { items: [] },
          info_analysis: {
            facts: [
              {
                item_key: 'fact_mono_0',
                text: '一日复盘个人花销严格限定个人账，与煤炉经营流水物理隔离。',
                domain: '钱',
                quote_anchor: '一日复盘里的个人花销必须跟煤炉公司经营账彻底隔开',
                turn_idx: 1,
              },
            ],
            verify: [],
            subtext: [],
            delta: { score: 'high', summary: '单人步行思考备忘：明确了复盘界面交互与个人账隔离两项设计边界。' },
          },
        },
        promises: [],
        people_increments: [],
      },
    },
  ],
  noiseSessions: [
    {
      id: 103,
      session_key: '2026-11-14:rec-noise-03',
      on_date: '2026-11-14',
      start_time: '12:41',
      end_time: '12:42',
      duration_minutes: 1,
      session_kind: 'noise',
      chunk_count: 1,
      char_count: 14,
      flagged: false,
      place: '示例大学生协',
      title: '12:41 环境碎片段（袋はご利用ですか）',
      review_state: 'pending',
    },
  ],
};

const _FIXTURE_WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function buildFixtureRibbon14d(selectedDate) {
  const target = selectedDate || '2026-11-14';
  const endD = new Date('2026-11-14T12:00:00+09:00');
  const out = [];
  for (let i = 13; i >= 0; i -= 1) {
    const cur = new Date(endD.getTime() - i * 86400000);
    const yyyy = cur.getUTCFullYear();
    const mm = String(cur.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(cur.getUTCDate()).padStart(2, '0');
    const iso = `${yyyy}-${mm}-${dd}`;
    const idx = 13 - i;
    const screenMin = [210, 295, 340, 180, 315, 260, 145, 330, 380, 275, 310, 225, 355, 384][idx];
    const steps = [6210, 8420, 9130, 5120, 7890, 8640, 4320, 9540, 10210, 7180, 8350, 6090, 8920, 7420][idx];
    const sleep = [7.1, 6.6, 7.4, 7.8, 6.2, 6.9, 8.1, 7.0, 6.4, 7.3, 6.9, 7.6, 6.5, 6.8][idx];
    const hasAudio = [false, true, false, false, true, false, false, true, true, false, true, false, true, true][idx];
    const hasGps = [false, true, true, false, true, true, false, true, true, false, true, true, true, true][idx];
    const pct = Math.min(100, Math.round((screenMin / 380) * 62 + (steps / 10000) * 34));
    const wk = _FIXTURE_WEEKDAYS[cur.getUTCDay()];
    out.push({
      date: iso,
      label: `${Number(mm)}/${Number(dd)}`,
      day_num: dd,
      weekday: wk,
      is_today: iso === '2026-11-14',
      is_selected: iso === target,
      screen_minutes: screenMin,
      steps,
      sleep_hours: sleep,
      audio_count: hasAudio ? 2 : 0,
      note_count: hasAudio ? 1 : 0,
      has_audio: hasAudio,
      has_gps: hasGps,
      intensity_pct: pct,
      tooltip: `${iso} ${wk} · 屏幕 ${screenMin}m · ${steps.toLocaleString()} 步 · 睡眠 ${sleep}h${hasGps ? ' · 含 GPS 轨迹' : ''}${hasAudio ? ' · 含录音' : ''}`,
    });
  }
  return out;
}

function buildFixtureRhythmReview(dateStr, days = 14) {
  const target = dateStr || '2026-11-14';
  const span = Math.max(7, Math.min(30, Number(days) || 14));
  const baseEnd = new Date('2026-11-14T12:00:00+09:00');
  const series = [];
  for (let i = span - 1; i >= 0; i -= 1) {
    const cur = new Date(baseEnd.getTime() - i * 86400000);
    const yyyy = cur.getUTCFullYear();
    const mm = String(cur.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(cur.getUTCDate()).padStart(2, '0');
    const iso = `${yyyy}-${mm}-${dd}`;
    const seed = (cur.getUTCDate() * 7 + i * 3) % 11;
    const macTot = 160 + seed * 18;
    const macDeep = Math.round(macTot * 0.76);
    const phoneMin = 58 + ((seed * 9) % 68);
    const steps = 5400 + seed * 490;
    const dist = Number((steps * 0.00074).toFixed(2));
    const sleep = Number((6.1 + (seed % 5) * 0.45).toFixed(1));
    const rhr = 56 + (seed % 6);
    const hrv = 48 + ((10 - seed) * 3);
    const hpDb = 61 + (seed % 9);
    const envDb = 52 + (seed % 7);
    const kcal = 380 + seed * 28;
    series.push({
      date: iso,
      label: `${Number(mm)}/${Number(dd)}`,
      day_num: dd,
      weekday: _FIXTURE_WEEKDAYS[cur.getUTCDay()],
      is_today: iso === '2026-11-14',
      is_selected: iso === target,
      mac_synced: true,
      mac_minutes: iso === '2026-11-14' ? 288 : macTot,
      mac_deep_minutes: iso === '2026-11-14' ? 240 : macDeep,
      phone_synced: true,
      phone_minutes: iso === '2026-11-14' ? 96 : phoneMin,
      screen_total_minutes: iso === '2026-11-14' ? 384 : (macTot + phoneMin),
      steps: iso === '2026-11-14' ? 7420 : steps,
      distance_km: iso === '2026-11-14' ? 5.48 : dist,
      sleep_hours: iso === '2026-11-14' ? 6.8 : sleep,
      resting_hr: iso === '2026-11-14' ? 58 : rhr,
      hrv_ms: iso === '2026-11-14' ? 64 : hrv,
      active_kcal: iso === '2026-11-14' ? 520 : kcal,
      exercise_minutes: 34,
      headphone_db: iso === '2026-11-14' ? 64 : hpDb,
      env_db: envDb,
    });
  }

  const selRow = series.find((s) => s.date === target) || series[series.length - 1];
  const isToday = target === '2026-11-14';
  const hourly = Array.from({ length: 24 }, (_, h) => {
    const future = isToday && h > 20;
    let mins = 0;
    let kind = 'rest';
    let topApp = '';
    if (!future) {
      if (h >= 10 && h <= 12) { mins = 46; kind = 'deep_code'; topApp = 'Cursor'; }
      else if (h >= 14 && h <= 16) { mins = 38; kind = 'reading'; topApp = 'Preview'; }
      else if (h === 17 || h === 19) { mins = 24; kind = 'comms'; topApp = 'Slack'; }
      else if (h === 20) { mins = 44; kind = 'deep_code'; topApp = 'Ghostty'; }
    }
    return {
      hour: h,
      minutes: mins,
      kind,
      top_app: topApp,
      label: future ? '还没到' : (mins > 0 ? `${topApp} 等 ${mins} 分钟` : '没有屏幕活动'),
      future,
      ref: { kind: 'rhythm', id: `${target}@hour:${String(h).padStart(2, '0')}` },
    };
  });

  const mkGroupItem = (metric, label, category, unit, pickFn, fmtFn) => {
    const pts = series.map((s) => ({
      date: s.date,
      label: s.label,
      is_selected: s.date === target,
      value: pickFn(s),
    }));
    const vals = pts.map((p) => p.value).filter((v) => v != null);
    const avg = vals.reduce((a, b) => a + b, 0) / Math.max(1, vals.length);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const dayV = pickFn(selRow);
    return {
      metric,
      label,
      category,
      unit,
      day_measured: dayV != null,
      day_value: dayV,
      day_display: fmtFn(dayV, true),
      latest_date: target,
      latest_display: fmtFn(dayV, true),
      recorded_days: vals.length,
      avg_display: fmtFn(avg, true),
      range_display: `${fmtFn(minV, false)} – ${fmtFn(maxV, true)}`,
      max_value: maxV,
      points: pts,
    };
  };

  return {
    ok: true,
    date: target,
    weekday: selRow.weekday,
    today: '2026-11-14',
    is_today: isToday,
    days: span,
    window_start: series[0].date,
    window_end: series[series.length - 1].date,
    ribbon_14d: buildFixtureRibbon14d(target),
    selected_day: {
      score_pct: Math.round(((Math.min(100, (selRow.mac_deep_minutes / 240) * 100)) + Math.min(100, (selRow.sleep_hours / 7.5) * 100) + Math.min(100, (selRow.steps / 8000) * 100)) / 3),
      nijika_note: `Mac 深度专注 ${(selRow.mac_deep_minutes / 60).toFixed(1)}h（总亮屏 ${selRow.mac_minutes}m） · 手机 ${selRow.phone_minutes}m · 睡眠 ${selRow.sleep_hours}h · 步数 ${selRow.steps.toLocaleString()}`,
      rings: {
        focus: { label: '深度专注', measured: true, pct: Math.min(100, Math.round((selRow.mac_deep_minutes / 240) * 100)), value_display: `${(selRow.mac_deep_minutes / 60).toFixed(1)}h`, target_display: '目标 4.0h' },
        sleep: { label: '睡眠恢复', measured: true, pct: Math.min(100, Math.round((selRow.sleep_hours / 7.5) * 100)), value_display: `${selRow.sleep_hours.toFixed(1)}h`, target_display: '目标 7.5h' },
        walk: { label: '日常步数', measured: true, pct: Math.min(100, Math.round((selRow.steps / 8000) * 100)), value_display: selRow.steps.toLocaleString(), target_display: '目标 8,000 步' },
      },
      vitals: [
        { label: '静息心率', value: `${selRow.resting_hr} bpm` },
        { label: 'HRV', value: `${selRow.hrv_ms} ms` },
        { label: '活动能量', value: `${selRow.active_kcal} kcal` },
        { label: '步行距离', value: `${selRow.distance_km} km` },
        { label: '耳机音量', value: `${selRow.headphone_db} dB` },
      ],
      mac: {
        synced: true,
        total_minutes: selRow.mac_minutes,
        deep_minutes: selRow.mac_deep_minutes,
        hourly_spectrum: hourly,
        top_apps: [
          { app: 'Cursor', minutes: 142, kind: 'deep_code' },
          { app: 'Ghostty', minutes: 58, kind: 'deep_code' },
          { app: 'Preview', minutes: 40, kind: 'reading' },
          { app: 'Arc', minutes: 32, kind: 'general' },
          { app: 'Slack', minutes: 16, kind: 'comms' },
        ],
      },
      phone: {
        synced: true,
        synced_until: isToday ? '2026-11-14T20:00:00+09:00' : `${target}T23:59:00+09:00`,
        unknown_from_hour: isToday ? 20 : 24,
        day_usage: {
          minutes: selRow.phone_minutes,
          hours: [
            { hour: 8, minutes: 14, top_app: 'LINE' },
            { hour: 12, minutes: 26, top_app: 'YouTube' },
            { hour: 18, minutes: 32, top_app: 'YouTube', live: isToday },
            { hour: 19, minutes: 24, top_app: 'X', live: isToday },
          ],
          top_apps: [
            { app: 'YouTube', minutes: 44 },
            { app: 'X', minutes: 28 },
            { app: 'LINE', minutes: 16 },
            { app: 'メルカリ', minutes: 8 },
          ],
        },
      },
      places: [
        { id: 1, label: '示例校区 A 号楼研究室', start_time: '14:30', end_time: '16:20' },
        { id: 2, label: '示例河岸步道', start_time: '18:15', end_time: '18:45' },
      ],
    },
    history: {
      days: span,
      window_start: series[0].date,
      window_end: series[series.length - 1].date,
      series,
      day_strips: series.map((row, idx) => {
        const wakeSlot = 5 + ((idx * 2 + 1) % 3); // 09:00–11:00 起床自然波动
        const bedSlot = 21 + (idx % 3);           // 01:00–03:00 入睡自然波动
        const rowToday = row.date === '2026-11-14';
        const cells = Array.from({ length: 24 }, (_, sl) => {
          const hr = (sl + 4) % 24;
          const isFut = rowToday && sl >= 17;
          let track = 'rest';
          if (isFut) track = 'future';
          else if (sl < wakeSlot || (!rowToday && sl >= bedSlot)) track = 'sleep';
          else if (sl === wakeSlot) track = 'phone';
          else if (sl >= wakeSlot + 1 && sl <= wakeSlot + 3) track = 'mac_deep';
          else if (idx % 2 === 0 && sl >= 10 && sl <= 12) track = 'place';
          else if (sl === 13 || sl === 16) track = 'phone';
          else if (sl >= 14 && sl <= 15) track = idx % 3 === 0 ? 'place' : 'mac_deep';
          else if (sl >= 17 && sl <= 19) track = 'mac_light';
          return {
            slot: sl,
            hour: hr,
            hour_label: `${String(hr).padStart(2, '0')}:00`,
            track,
            future: isFut,
            mac_minutes: track === 'mac_deep' ? 48 : (track === 'mac_light' ? 26 : 0),
            phone_minutes: track === 'phone' ? 28 : 4,
          };
        });
        const wakeH = String((wakeSlot + 4) % 24).padStart(2, '0');
        const bedH = String((bedSlot + 4) % 24).padStart(2, '0');
        return {
          date: row.date,
          label: row.label,
          weekday: row.weekday,
          is_today: rowToday,
          is_selected: row.date === target,
          sleep_hours: row.sleep_hours,
          sleep_window: rowToday ? `04:00–${wakeH}:15` : `04:00–${wakeH}:15 / ${bedH}:30–04:00`,
          mac_deep_minutes: row.mac_deep_minutes,
          screen_total_minutes: row.screen_total_minutes,
          cells,
        };
      }),
      health_groups: [
        {
          category: '睡眠与恢复',
          items: [
            mkGroupItem('sleep', '睡眠时长', '睡眠与恢复', '小时', (s) => s.sleep_hours, (v, u) => `${v.toFixed(1)}${u ? ' 小时' : ''}`),
          ],
        },
        {
          category: '日常活动',
          items: [
            mkGroupItem('steps', '步数', '日常活动', '步', (s) => s.steps, (v, u) => `${Math.round(v).toLocaleString()}${u ? ' 步' : ''}`),
            mkGroupItem('distance', '步行跑步距离', '日常活动', 'km', (s) => s.distance_km, (v, u) => `${v.toFixed(2)}${u ? ' km' : ''}`),
            mkGroupItem('active_energy', '活动能量', '日常活动', 'kcal', (s) => s.active_kcal, (v, u) => `${Math.round(v)}${u ? ' kcal' : ''}`),
          ],
        },
        {
          category: '心血管与呼吸',
          items: [
            mkGroupItem('resting_hr', '静息心率', '心血管与呼吸', 'bpm', (s) => s.resting_hr, (v, u) => `${Math.round(v)}${u ? ' bpm' : ''}`),
            mkGroupItem('hrv', '心率变异性', '心血管与呼吸', 'ms', (s) => s.hrv_ms, (v, u) => `${Math.round(v)}${u ? ' ms' : ''}`),
          ],
        },
        {
          category: '听觉与环境',
          items: [
            mkGroupItem('headphone_audio', '耳机音量', '听觉与环境', 'dB', (s) => s.headphone_db, (v, u) => `${Math.round(v)}${u ? ' dB' : ''}`),
          ],
        },
      ],
    },
  };
}

function buildFixtureFootprintsSummary(dateStr, compact = false) {
  const target = dateStr || '2026-11-14';
  if (target === '2026-11-01') {
    return {
      has_gps: false,
      point_count: 0,
      stop_count: 0,
      photo_pin_count: 0,
      session_pin_count: 0,
      distance_m: 0,
      distance_display: '0 m',
      moving_minutes: 0,
      walking_m: 0,
      walking_display: '0 m',
      transit_m: 0,
      transit_display: '0 m',
      max_speed_kmh: 0,
      start_time: '',
      end_time: '',
      bounds: null,
      segments: [],
      stops: [],
      session_pins: [],
      unlocated_places: [
        { id: 11, name: '示例大学图书馆', area: '新宿区', start_time: '14:00', end_time: '16:30', duration_minutes: 150 },
      ],
      ...(compact ? {} : { photo_pins: [], itinerary: [], replay_points: [] }),
    };
  }

  const baseEpoch = Math.floor(new Date(`${target}T12:15:00+09:00`).getTime() / 1000);
  const walk1 = [
    [35.7094, 139.7204, baseEpoch, 4.4],
    [35.6540, 139.7750, baseEpoch + 240, 4.6],
    [35.7082, 139.7166, baseEpoch + 510, 4.5],
    [35.7075, 139.7138, baseEpoch + 780, 4.8],
    [35.7068, 139.7104, baseEpoch + 1050, 4.7],
    [35.6510, 139.7710, baseEpoch + 1320, 4.2],
  ];
  const subwayGap = [
    [35.6510, 139.7710, baseEpoch + 14760, 0.0],
    [35.7128, 139.7039, baseEpoch + 15360, 28.0],
  ];
  const transitLeg = [
    [35.7128, 139.7039, baseEpoch + 15360, 24.5],
    [35.7142, 139.7062, baseEpoch + 15540, 26.8],
    [35.7151, 139.7096, baseEpoch + 15720, 22.0],
    [35.7139, 139.7118, baseEpoch + 15900, 18.4],
  ];
  const riverWalk = [
    [35.7139, 139.7118, baseEpoch + 21300, 4.5],
    [35.7134, 139.7092, baseEpoch + 21660, 4.8],
    [35.7129, 139.7064, baseEpoch + 22080, 4.6],
    [35.7125, 139.7036, baseEpoch + 22560, 4.4],
    [35.7131, 139.7019, baseEpoch + 23100, 4.2],
  ];

  const stops = [
    {
      index: 1,
      lat: 35.6540,
      lon: 139.7750,
      start_time: '12:25',
      end_time: '13:05',
      duration_minutes: 40,
      duration_display: '40m',
      name: '示例大学生协食堂',
      is_unnamed: false,
      area: '新宿区',
      sessions: [],
      photo_count: 1,
    },
    {
      index: 2,
      lat: 35.6510,
      lon: 139.7710,
      start_time: '14:30',
      end_time: '16:20',
      duration_minutes: 110,
      duration_display: '1h50m',
      name: '示例校区 A 号楼研究室',
      is_unnamed: false,
      area: '新宿区',
      sessions: [
        { id: 101, title: '示例大学ゼミ・声学基线与采样率核对', start_time: '15:10', duration_minutes: 38 },
      ],
      photo_count: 2,
    },
    {
      index: 3,
      lat: 35.6580,
      lon: 139.7690,
      start_time: '18:15',
      end_time: '18:48',
      duration_minutes: 33,
      duration_display: '33m',
      name: '示例河岸步道',
      is_unnamed: false,
      area: '新宿区',
      sessions: [
        { id: 102, title: '散步独白 · 复盘模块双栏布局灵感', start_time: '18:22', duration_minutes: 14 },
      ],
      photo_count: 1,
    },
  ];

  const segments = [
    {
      mode: 'walking',
      mode_label: '步行',
      is_gap: false,
      start_time: '12:15',
      end_time: '14:28',
      distance_m: 1580,
      duration_s: 980,
      points: walk1,
    },
    {
      mode: 'gap',
      mode_label: '地下/断信号',
      is_gap: true,
      start_time: '16:21',
      end_time: '16:31',
      distance_m: 820,
      duration_s: 600,
      points: subwayGap,
    },
    {
      mode: 'transit',
      mode_label: '乘车',
      is_gap: false,
      start_time: '16:31',
      end_time: '16:40',
      distance_m: 2240,
      duration_s: 540,
      points: transitLeg,
    },
    {
      mode: 'walking',
      mode_label: '步行',
      is_gap: false,
      start_time: '18:10',
      end_time: '18:50',
      distance_m: 2310,
      duration_s: 1200,
      points: riverWalk,
    },
  ];

  const sessionPins = [
    {
      id: 101,
      session_key: `${target}:rec-zemi-01`,
      title: '示例大学ゼミ・声学基线与采样率核对',
      start_time: '15:10',
      end_time: '15:48',
      duration_minutes: 38,
      lat: 35.6510,
      lon: 139.7710,
      stop_index: 2,
      place: '示例校区 A 号楼研究室',
    },
    {
      id: 102,
      session_key: `${target}:rec-walk-02`,
      title: '散步独白 · 复盘模块双栏布局灵感',
      start_time: '18:22',
      end_time: '18:36',
      duration_minutes: 14,
      lat: 35.6580,
      lon: 139.7690,
      stop_index: 3,
      place: '示例河岸步道',
    },
  ];

  const bounds = {
    min_lat: 35.6510,
    max_lat: 35.7151,
    min_lon: 139.7019,
    max_lon: 139.7204,
    center_lat: 35.7106,
    center_lon: 139.7111,
  };

  const out = {
    has_gps: true,
    point_count: 201,
    stop_count: stops.length,
    photo_pin_count: 3,
    session_pin_count: sessionPins.length,
    distance_m: 6130,
    distance_display: '6.13 km',
    moving_minutes: 29,
    walking_m: 3890,
    walking_display: '3.89 km',
    transit_m: 2240,
    transit_display: '2.24 km',
    max_speed_kmh: 28.4,
    start_time: '12:15',
    end_time: '18:50',
    bounds,
    segments,
    stops,
    session_pins: sessionPins,
    unlocated_places: [],
  };

  if (!compact) {
    out.photo_pins = [
      { lat: 35.6540, lon: 139.7750, time: '12:40', count: 1, favorite_count: 0, place: '示例大学生协食堂' },
      { lat: 35.7063, lon: 139.7071, time: '15:52', count: 2, favorite_count: 1, place: 'A 号楼声学实验台' },
      { lat: 35.7128, lon: 139.7046, time: '18:34', count: 1, favorite_count: 0, place: '示例河畔桥' },
    ];
    out.itinerary = [
      { kind: 'stop', ...stops[0] },
      { kind: 'move', mode: 'walking', mode_label: '步行', start_time: '13:05', end_time: '14:30', duration_minutes: 16, distance_m: 1580, distance_display: '1.58 km' },
      { kind: 'stop', ...stops[1] },
      { kind: 'move', mode: 'transit', mode_label: '乘车', start_time: '16:20', end_time: '18:15', duration_minutes: 19, distance_m: 2240, distance_display: '2.24 km' },
      { kind: 'stop', ...stops[2] },
    ];
    const fmtClock = (ep) => {
      const d = new Date(ep * 1000);
      const p = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      }).formatToParts(d).map((x) => [x.type, x.value]));
      return `${p.hour}:${p.minute}`;
    };
    out.replay_points = [...walk1, ...transitLeg, ...riverWalk].map((pt, idx) => ({
      lat: pt[0],
      lon: pt[1],
      t: pt[2],
      time: fmtClock(pt[2]),
      speed_kmh: pt[3],
      mode: idx >= walk1.length && idx < walk1.length + transitLeg.length ? 'transit' : 'walking',
    }));
  }
  return out;
}

function buildFixtureFootprintsReview(dateStr, days = 1) {
  const target = dateStr || '2026-11-14';
  const span = days >= 14 ? 14 : (days >= 7 ? 7 : 1);
  const selectedDay = buildFixtureFootprintsSummary(target, false);
  const trails = span > 1 ? [
    {
      date: '2026-11-13',
      label: '11/13',
      weekday: '周五',
      distance_m: 2230,
      distance_display: '2.23 km',
      stop_count: 3,
      points: [
        [35.7062, 139.7710],
        [35.7044, 139.7041],
        [35.7019, 139.7026],
        [35.6996, 139.7034],
      ],
    },
    {
      date: '2026-11-10',
      label: '11/10',
      weekday: '周二',
      distance_m: 11260,
      distance_display: '11.26 km',
      stop_count: 6,
      points: [
        [35.6540, 139.7750],
        [35.7056, 139.7262],
        [35.7022, 139.7348],
        [35.7005, 139.7412],
      ],
    },
    {
      date: '2026-11-09',
      label: '11/09',
      weekday: '周一',
      distance_m: 6560,
      distance_display: '6.56 km',
      stop_count: 3,
      points: [
        [35.6580, 139.7690],
        [35.7178, 139.7065],
        [35.7235, 139.7098],
        [35.7289, 139.7114],
      ],
    },
  ] : [];

  const overlayBounds = span > 1 ? {
    min_lat: 35.6996,
    max_lat: 35.7289,
    min_lon: 139.7019,
    max_lon: 139.7412,
    center_lat: 35.7142,
    center_lon: 139.7215,
  } : selectedDay.bounds;

  return {
    ok: true,
    date: target,
    weekday: '周六',
    today: '2026-11-14',
    is_today: target === '2026-11-14',
    days: span,
    ribbon_14d: buildFixtureRibbon14d(target),
    selected_day: selectedDay,
    overlay: {
      days: span,
      window_start: span >= 14 ? '2026-11-01' : '2026-11-08',
      window_end: '2026-11-14',
      bounds: overlayBounds,
      trails,
      days_with_gps_14d: 10,
      total_distance_14d_m: 48620,
      total_distance_14d_display: '48.62 km',
    },
  };
}

function buildFixtureDailyReview(dateStr) {
  const target = dateStr || '2026-11-14';
  const trackPlan = [
    'sleep', 'sleep', 'sleep', 'rest',
    'place', 'mac_light', 'mac_deep', 'mac_deep',
    'phone', 'mac_deep', 'mac_deep', 'place',
    'mac_light', 'phone', 'place', 'mac_deep',
    'phone', 'future', 'future', 'future',
    'future', 'future', 'future', 'future',
  ];
  const slots = trackPlan.map((track, sl) => {
    const h = (sl + 4) % 24;
    const lbl = `${String(h).padStart(2, '0')}:00`;
    const macMin = track === 'mac_deep' ? 48 : (track === 'mac_light' ? 24 : 0);
    const phoneMin = track === 'phone' ? 32 : 4;
    const place = (sl >= 10 && sl <= 12) ? '示例校区 A 号楼研究室' : (sl === 14 ? '示例河岸步道' : '');
    const parts = [lbl];
    if (track === 'sleep') parts.push('睡眠段');
    if (macMin) parts.push(`Mac Cursor ${macMin}分`);
    if (phoneMin >= 15) parts.push(`手机 YouTube ${phoneMin}分`);
    if (place) parts.push(`在 ${place}`);
    return {
      slot: sl,
      hour_label: lbl,
      track,
      future: track === 'future',
      mac_minutes: macMin,
      mac_app: macMin ? 'Cursor' : '',
      phone_minutes: track === 'future' ? 0 : phoneMin,
      phone_app: phoneMin >= 15 ? 'YouTube' : '',
      place,
      tooltip: parts.join(' · '),
    };
  });

  const s101 = FIXTURE_REVIEW_STATE.sessions[0];
  const unappliedPromises = (s101.analysis.promises || []).filter(
    (p) => !s101.applied_items[p.item_key]?.active,
  );

  const postponeKey = `daily_postpone_promise:51:2026-11-15`;
  const batchKey = `daily_batch_promises:${target}`;
  const journalKey = `daily_save_journal:${target}`;

  const fpSummary = buildFixtureFootprintsSummary(target, true);
  const fpStops = fpSummary.stops || [];
  const s102 = FIXTURE_REVIEW_STATE.sessions[1];
  const segments96 = Array.from({ length: 96 }, (_, q) => {
    const sl = Math.floor(q / 4);
    const base = slots[sl] || slots[0];
    const startMin = q * 15;
    const fmtQ = (m) => {
      const tot = (240 + m) % 1440;
      return `${String(Math.floor(tot / 60)).padStart(2, '0')}:${String(tot % 60).padStart(2, '0')}`;
    };
    const stLbl = fmtQ(startMin);
    const etLbl = fmtQ(startMin + 15);
    let track = base.track;
    if (q >= 0 && q < 23) track = 'sleep';
    else if (q >= 23 && q < 26) track = 'phone';
    else if (q >= 26 && q < 33) track = 'mac_deep';
    else if (q === 33) track = 'transit';
    else if (q >= 34 && q < 36) track = 'place';
    else if (q >= 36 && q < 42) track = 'mac_deep';
    else if (q >= 42 && q < 50) track = 'place';
    else if (q === 50) track = 'transit';
    else if (q >= 51 && q < 57) track = 'mac_light';
    else if (q >= 57 && q < 60) track = 'place';
    else if (q >= 60 && q < 66) track = 'mac_deep';
    else if (q >= 66 && q < 68) track = 'phone';
    const isFut = track === 'future';
    const macM = isFut ? 0 : (track === 'mac_deep' ? 13 : (track === 'mac_light' ? 8 : (track === 'place' && q >= 43 && q <= 46 ? 7 : 0)));
    const phM = isFut ? 0 : (track === 'phone' ? 11 : ((q === 34 || q === 50 || q === 53) ? 6 : 0));
    const plName = (q >= 34 && q < 36 && fpStops[0]) ? fpStops[0].name
      : ((q >= 42 && q < 50 && fpStops[1]) ? fpStops[1].name
        : ((q >= 57 && q < 60 && fpStops[2]) ? fpStops[2].name : ''));
    const tipBits = [`${stLbl}–${etLbl}`];
    if (track === 'sleep') tipBits.push('睡眠 · 按起床活动对齐');
    if (plName) tipBits.push(`在 ${plName}`);
    else if (track === 'transit') tipBits.push('步行 / 乘车移动');
    if (macM > 0) tipBits.push(`Mac Cursor ${macM}m`);
    if (phM > 0) tipBits.push(`手机 ${q < 26 ? 'LINE' : 'YouTube'} ${phM}m`);
    return {
      idx: q,
      start_time: stLbl,
      end_time: etLbl,
      track,
      future: isFut,
      mac_minutes: macM,
      mac_pct: Math.min(100, Math.round((macM / 15) * 100)),
      mac_kind: track === 'mac_deep' ? 'deep_code' : 'general',
      mac_app: macM > 0 ? 'Cursor' : '',
      phone_minutes: phM,
      phone_pct: Math.min(100, Math.round((phM / 15) * 100)),
      phone_app: phM > 0 ? (q < 26 ? 'LINE' : 'YouTube') : '',
      phone_live: false,
      place: plName,
      tooltip: tipBits.join(' · '),
    };
  });

  const dayBlocks = [
    {
      start_time: '00:00', end_time: '08:45', duration_minutes: 525, duration_label: '8h 45m',
      kind: 'sleep', badge: '睡眠', title: '夜间睡眠', sub: '静息 58 bpm',
      carry_prev: '承接前夜 23:30 · 整觉 9.2h',
      companions: [],
    },
    {
      start_time: '09:45', end_time: '10:30', duration_minutes: 45, duration_label: '45m',
      kind: 'phone', badge: '醒来缓冲', title: '醒来缓冲 · LINE / X', sub: '手机 LINE 16m · X 14m',
      companions: [],
    },
    {
      start_time: '10:30', end_time: '12:15', duration_minutes: 105, duration_label: '1h 45m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Ghostty',
      sub: 'Cursor 68m · Ghostty 28m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:11` },
      hour_ref_label: `${target} 11:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '12:15', end_time: '13:05', duration_minutes: 50, duration_label: '50m',
      kind: 'place', badge: '外出驻留', title: fpStops[0]?.name || '午间外出',
      place_name: fpStops[0]?.name || '',
      sub: '步行 12m · 期间手机 YouTube 14m',
      companions: [],
    },
    {
      start_time: '13:05', end_time: '14:30', duration_minutes: 85, duration_label: '1h 25m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Preview',
      sub: 'Cursor 44m · Preview 26m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:13` },
      hour_ref_label: `${target} 13:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '14:30', end_time: '16:20', duration_minutes: 110, duration_label: '1h 50m',
      kind: 'place', badge: '外出驻留', title: fpStops[1]?.name || '下午驻留',
      place_name: fpStops[1]?.name || '',
      sub: 'Mac Cursor 28m · 手机 6m',
      companions: [
        { kind: 'event', time: '15:00–16:00', badge: '日程', title: '研究个别讨论', sub: fpStops[1]?.area || '' },
        {
          kind: 'session', time: `${s101.start_time}–${s101.end_time}`, badge: '★ 重点录音',
          title: s101.title, sub: `${s101.duration_minutes}m · 2 项约定`,
          session_id: s101.id, flagged: true,
        },
        { kind: 'talk', time: '16:05', badge: '对话', title: '刚把双通道采样和周三截止时间对完。', sub: '' },
      ],
    },
    {
      start_time: '16:20', end_time: '18:15', duration_minutes: 115, duration_label: '1h 55m',
      kind: 'mac_light', badge: '移动与桌面', title: '乘车折返与桌面资料整理 · Arc / Slack',
      sub: '乘车 2.24 km · Mac Arc 32m · 手机 16m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:17` },
      hour_ref_label: `${target} 17:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '18:15', end_time: '18:50', duration_minutes: 35, duration_label: '35m',
      kind: 'place', badge: '外出驻留', title: fpStops[2]?.name || '傍晚散步',
      place_name: fpStops[2]?.name || '',
      sub: '步行 2.31 km',
      companions: s102 ? [{
        kind: 'session', time: `${s102.start_time}–${s102.end_time}`, badge: '录音对话',
        title: s102.title, sub: `${s102.duration_minutes}m`,
        session_id: s102.id, flagged: false,
      }] : [],
    },
    {
      start_time: '18:50', end_time: '21:00', duration_minutes: 130, duration_label: '2h 10m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Ghostty',
      sub: 'Cursor 62m · Ghostty 30m · 手机 YouTube 24m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:19` },
      hour_ref_label: `${target} 19:00 桌面窗口采样`,
      companions: [
        { kind: 'deliverable', time: '19:40', badge: '箱庭上线', title: '复盘模块四维参谋底座与防幻觉门禁', sub: '', deliverable_id: 9 },
        { kind: 'event', time: '20:00–21:30', badge: '日程', title: '整理 48kHz 混响消融脚本', sub: '' },
      ],
    },
  ];

  return {
    ok: true,
    date: target,
    weekday: '周六',
    today: '2026-11-14',
    is_today: target === '2026-11-14',
    cutoff_label: '00:00 – 24:00',
    llm_ready: true,
    ribbon_14d: buildFixtureRibbon14d(target),
    footprints: fpSummary,
    day_notes: [],
    day_blocks: dayBlocks,
    timeline: [
      { time: '14:30', end_time: '16:20', kind: 'place', badge: '足迹', title: '示例校区 A 号楼研究室', sub: '新宿区' },
      { time: '15:00', end_time: '16:00', kind: 'event', badge: '日程', title: '示例大学ゼミ個別相談', sub: 'A 号楼' },
      { time: '15:10', end_time: '15:48', kind: 'session', badge: '★ 重点录音', title: '示例大学ゼミ・声学基线与采样率核对', sub: '38 分钟 · 示例校区 A 号楼研究室 · 2 项承诺 · 中间发表定在 11 月 26 日', session_id: 101, flagged: true, review_state: 'ready' },
      { time: '16:05', end_time: '', kind: 'talk', badge: '对话', title: '导师今天突然改口说一开始就该上 48kHz 双通道，还好把死线谈到了周三中午前。', sub: '' },
      { time: '18:15', end_time: '18:45', kind: 'place', badge: '足迹', title: '示例河岸步道', sub: '新宿区' },
      { time: '18:22', end_time: '18:36', kind: 'session', badge: '录音对话', title: '散步独白 · 复盘模块双栏布局灵感', sub: '14 分钟 · 示例河岸步道 · 复盘页右栏要像音栖歌词流一样只高亮锚点句', session_id: 102, flagged: false, review_state: 'pending' },
      { time: '19:40', end_time: '', kind: 'deliverable', badge: '工坊交付', title: '[箱庭] 复盘模块四维参谋底座与防幻觉门禁', sub: 'verified · 28 通过', deliverable_id: 9 },
      { time: '20:00', end_time: '21:30', kind: 'event', badge: '日程', title: '整理 48kHz 混响消融脚本', sub: '' },
    ],
    spectrum: {
      window_start: `${target}T04:00:00+09:00`,
      window_end: '2026-11-15T04:00:00+09:00',
      slots,
      segments: segments96,
      place_spans: fpStops.map((st, idx) => ({
        kind: 'place',
        label: st.name,
        start_time: st.start_time,
        end_time: st.end_time,
        offset_pct: idx === 0 ? 35.1 : (idx === 1 ? 43.8 : 59.4),
        span_pct: idx === 0 ? 3.5 : (idx === 1 ? 7.6 : 2.5),
      })),
      sleep_spans: [
        { start_time: '04:00', end_time: '09:45', minutes: 345, hours: 5.8, source: 'health_aligned', label: '睡眠 · 按起床活动对齐' },
      ],
      places: [
        { id: 1, label: '示例校区 A 号楼研究室', area: '新宿区', start_time: '14:30', end_time: '16:20' },
        { id: 2, label: '示例河岸步道', area: '新宿区', start_time: '18:15', end_time: '18:45' },
      ],
      session_anchors: FIXTURE_REVIEW_STATE.sessions.map((s) => ({
        id: s.id,
        title: s.title,
        start_time: s.start_time,
        end_time: s.end_time,
        offset_pct: s.offset_pct,
        span_pct: s.span_pct,
        flagged: s.flagged,
        session_kind: s.session_kind,
      })),
    },
    kpis: {
      mac_screen: {
        synced: true,
        total_minutes: 288,
        deep_minutes: 240,
        display: '4.0h',
        sub: '总亮屏 288 分钟 · Cursor / 终端为主',
      },
      phone_screen: {
        synced: true,
        minutes: 96,
        display: '96m',
        sub: 'YouTube 44m · X 28m',
      },
      sleep: {
        synced: true,
        any_body_synced: true,
        hours: 6.8,
        steps: 7420,
        resting_hr: 58,
        display: '6.8h',
        sub: '步数 7,420 · 静息 58 bpm',
      },
      conversations: {
        session_count: 2,
        note_count: 0,
        talk_lines: 3,
        display: '2 场',
        sub: '2 件约定待记下',
      },
      personal_spend: {
        expense_jpy: 1680,
        income_jpy: 0,
        other_currencies: {},
        tx_count: 2,
        display: '¥1,680',
        sub: '个人账 2 笔（不含煤炉公司账）',
      },
    },
    reconcile: {
      events: [
        { id: 'ev-1', title: '示例大学ゼミ個別相談', start_time: '15:00', end_time: '16:00', all_day: false, location: 'A 号楼' },
        { id: 'ev-2', title: '整理 48kHz 混响消融脚本', start_time: '20:00', end_time: '21:30', all_day: false, location: '' },
      ],
      carryovers: [
        {
          kind: 'promise',
          id: 51,
          title: '给田中健太补发声学基线参数表',
          direction: '我答应的',
          person_name: '田中健太',
          due: '2026-11-11',
          overdue_days: 3,
        },
      ],
      deliverables: [
        { id: 9, project: '箱庭', title: '复盘模块四维参谋底座与防幻觉门禁', state: 'verified', test_passed: 28, test_failed: 0 },
      ],
    },
    finance: {
      items: [
        { id: 301, direction: '支出', amount: 980, currency: 'JPY', amount_text: '-¥980', title: '示例大学生协食堂', category: '餐饮', note: '午饭定食' },
        { id: 302, direction: '支出', amount: 700, currency: 'JPY', amount_text: '-¥700', title: '猿田彦珈琲', category: '咖啡', note: '手冲黑咖' },
      ],
      expense_text: '¥1,680',
      income_text: '',
    },
    sessions: {
      items: FIXTURE_REVIEW_STATE.sessions.map(({ speakers, speaker_stats, chapters, turns, analysis, applied_items, ...summary }) => summary),
      noise_count: FIXTURE_REVIEW_STATE.noiseSessions.length,
    },
    daytalk: {
      total_lines: 3,
      web_lines: 2,
      qq_lines: 1,
      samples: [
        { at: '16:05', where: '对话', text: '导师今天突然改口说一开始就该上 48kHz 双通道，还好把死线谈到了周三中午前。' },
        { at: '19:12', where: 'QQ', text: '晚饭后把复盘页的无框透明玻璃骨架理顺。' },
      ],
      journals: [],
    },
    mentor: {
      headline: '主线编码推进扎实（Mac 深度 4.0h），但午后与傍晚两段手机刷屏吃掉 96 分钟，且对田中的参数表已连拖 3 天。',
      body: `「给田中健太补发声学基线参数表」已逾期 3 天未结清；今天 15:10 ゼミ面谈新产生 ${unappliedPromises.length} 项双向承诺（周三交 48kHz 混响对比表），不今晚落表很容易再次滑脱。`,
      calibration: '先用下方收口胶囊把今日ゼミ承诺入库；田中那份参数表今晚顺手跟询问 NAS 路径的消息合并发出，别再顺延第 4 天。',
      source: 'llm',
    },
    wrapup_actions: [
      {
        item_key: postponeKey,
        label: '将「给田中健太补发声学基线参数表」顺延至 11-15',
        sub: '已经拖了 3 天',
        payload: { scope: 'daily', on_date: target, item_key: postponeKey, kind: 'postpone_promise', promise_id: 51, due: '2026-11-15' },
        applied: FIXTURE_REVIEW_STATE.dailyApplied[postponeKey] || null,
      },
      {
        item_key: batchKey,
        label: '把今天录音里答应的 2 件事记下',
        sub: '首项：周三上午前邮件提交 48kHz 混响时间分档对比表',
        payload: { scope: 'daily', on_date: target, item_key: batchKey, kind: 'batch_promises', rows: s101.analysis.promises },
        applied: FIXTURE_REVIEW_STATE.dailyApplied[batchKey] || null,
      },
      {
        item_key: `daily_diary_interview:${target}`,
        label: '聊聊今天，写成日记',
        sub: '围绕今天的重点对话和行程聊几句，把你的想法聊完再写成日记',
        payload: {
          scope: 'daily',
          on_date: target,
          item_key: `daily_diary_interview:${target}`,
          kind: 'diary_interview',
          title: `${target} 日记采访`,
          prompt: `帮我做一下 ${target} 的日记采访。请先围绕今天发生的事问我 2 到 3 个问题，等我回答完再整理成第一人称日记。`,
        },
        applied: null,
      },
    ],
  };
}

export async function fetchDailyReview({ date = '', refresh = false, signal } = {}) {
  if (isFixtureMode()) return buildFixtureDailyReview(date || '2026-11-14');
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (refresh) qs.set('refresh', '1');
  const qStr = qs.toString();
  return api(`/api/space/review/daily${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

// 定稿的日页：这一天过完以后原样存下的那一份（那天说的话、日记、听的歌……）。还没定稿时 frozen 是 false、page 是空的
export async function fetchDayPage({ date = '', signal } = {}) {
  if (isFixtureMode()) {
    return {
      frozen: true, date: date || '2026-11-14', version: 1, versions: 1, frozen_at: '2026-11-15T00:12:00+09:00', counts: {},
      page: {
        words: [
          { at: '10:20', text: '今天把论文的实验部分重新理了一遍，比想的顺。' },
          { at: '21:40', text: '有点累，但是这一天过得挺扎实的。\n想把这种感觉记下来。', where: '助手书房' },
        ],
        journal: [{ body: '上午理顺了论文的实验部分。\n晚上有点累，但觉得这一天过得扎实。', tags: '聊天' }],
        music: { plays: 42, top: [{ title: 'Nevermore', artist: '理芽', times: 6 }, { title: '星座になれたら', artist: '示例乐队', times: 3 }] },
        photos: { count: 13, places: [{ name: 'Chiyoda', count: 3 }] },
      },
    };
  }
  const qs = new URLSearchParams({ only: 'frozen' });
  if (date) qs.set('date', date);
  return api(`/api/day-page?${qs.toString()}`, signal ? { signal } : {});
}

export async function fetchReviewFootprints({ date = '', days = 1, signal } = {}) {
  if (isFixtureMode()) return buildFixtureFootprintsReview(date || '2026-11-14', days);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (days && Number(days) > 1) qs.set('days', String(days));
  const qStr = qs.toString();
  return api(`/api/space/review/footprints${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function fetchReviewRhythm({ date = '', days = 14, signal } = {}) {
  if (isFixtureMode()) return buildFixtureRhythmReview(date || '2026-11-14', days);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (days) qs.set('days', String(days));
  const qStr = qs.toString();
  return api(`/api/space/review/rhythm${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function fetchReviewSessions({ date = '', signal } = {}) {
  if (isFixtureMode()) {
    const d = date || '2026-11-14';
    return {
      ok: true,
      date: d,
      weekday: '周六',
      today: '2026-11-14',
      llm_ready: true,
      ribbon_14d: buildFixtureRibbon14d(d),
      day_notes: [],
      sessions: FIXTURE_REVIEW_STATE.sessions.map(({ speakers, speaker_stats, chapters, turns, analysis, applied_items, ...s }) => ({ ...s, on_date: d })),
      noise_sessions: FIXTURE_REVIEW_STATE.noiseSessions,
      voices_pending: FIXTURE_REVIEW_STATE.voices.filter((v) => v.pending).length,
      people: [...FIXTURE_REVIEW_STATE.people],
    };
  }
  const qs = date ? `?date=${encodeURIComponent(date)}` : '';
  return api(`/api/space/review/sessions${qs}`, signal ? { signal } : {});
}

function fixtureVoicesPack() {
  const voices = FIXTURE_REVIEW_STATE.voices.map((v) => ({ ...v }))
    .sort((a, b) => (Number(b.pending) - Number(a.pending)) || (b.seconds - a.seconds));
  return { ok: true, voices, pending: voices.filter((v) => v.pending).length, people: [...FIXTURE_REVIEW_STATE.people] };
}

// 声纹确认页：还没认的声音（各带三段试听）和认过的
export async function fetchReviewVoices() {
  if (isFixtureMode()) return fixtureVoicesPack();
  return api('/api/space/review/voices');
}

// 点了这个声音是谁。payload.as：self 是我 / person（person_id 或 new_person_name）/ noise 环境声或广播 / unknown 不认识 / pending 放回待认
export async function confirmReviewVoice(voiceId, payload) {
  if (isFixtureMode()) {
    const v = FIXTURE_REVIEW_STATE.voices.find((x) => x.id === Number(voiceId));
    if (!v) throw new Error('找不到这个声音');
    const as = String(payload.as || '');
    Object.assign(v, { pending: as === 'pending', suggest: null, person_id: null, mixed: as === 'mixed' });
    if (as === 'self') Object.assign(v, { kind: 'self', name: '我' });
    else if (as === 'noise') Object.assign(v, { kind: 'nonspeech', name: '环境声或广播' });
    else if (as === 'person') {
      let p = payload.person_id ? FIXTURE_REVIEW_STATE.people.find((x) => x.id === Number(payload.person_id)) : null;
      const typed = String(payload.new_person_name || '').trim();
      if (!p && typed) {
        p = FIXTURE_REVIEW_STATE.people.find((x) => x.name === typed);
        if (!p) {
          p = { id: FIXTURE_REVIEW_STATE.people.length + 20, name: typed, relation: '' };
          FIXTURE_REVIEW_STATE.people.push(p);
        }
      }
      if (!p) throw new Error('要选一个人或写个名字');
      Object.assign(v, { kind: 'person', name: p.name, person_id: p.id });
    } else Object.assign(v, { kind: 'unknown', name: as === 'mixed' ? '多人混着说' : '' });
    return { done: { id: v.id, kind: v.kind }, ...fixtureVoicesPack() };
  }
  return post(`/api/space/review/voices/${Number(voiceId)}`, payload);
}

// 试听一句的地址。服务器从谷歌网盘现取现切，不存；试验数据里放一段 3 秒的静音
let fixtureSilentWav = '';
function fixtureSilentWavUrl() {
  if (!fixtureSilentWav) {
    const n = 8000 * 3;
    const buf = new DataView(new ArrayBuffer(44 + n));
    const put = (at, text) => [...text].forEach((ch, i) => buf.setUint8(at + i, ch.charCodeAt(0)));
    put(0, 'RIFF'); buf.setUint32(4, 36 + n, true); put(8, 'WAVEfmt '); buf.setUint32(16, 16, true);
    buf.setUint16(20, 1, true); buf.setUint16(22, 1, true); buf.setUint32(24, 8000, true); buf.setUint32(28, 8000, true);
    buf.setUint16(32, 1, true); buf.setUint16(34, 8, true); put(36, 'data'); buf.setUint32(40, n, true);
    for (let i = 0; i < n; i += 1) buf.setUint8(44 + i, 128);
    fixtureSilentWav = URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
  }
  return fixtureSilentWav;
}

export function reviewVoiceClipUrl(clip) {
  if (isFixtureMode()) return fixtureSilentWavUrl();
  return `/api/space/review/voices/clip?chunk=${encodeURIComponent(clip.chunk)}&seq=${Number(clip.seq)}`;
}

export async function fetchReviewSessionDetail(sessionId, { date = '', sessionKey = '', signal } = {}) {
  if (isFixtureMode()) {
    const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(sessionId))
      || FIXTURE_REVIEW_STATE.noiseSessions.find((s) => Number(s.id) === Number(sessionId))
      || FIXTURE_REVIEW_STATE.sessions[0];
    return {
      ok: true,
      session: { turns: [], speakers: [], chapters: [], applied_items: {}, analysis: {}, clean: {}, ...found, llm_ready: true },
      people: [...FIXTURE_REVIEW_STATE.people],
    };
  }
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (sessionKey) qs.set('session_key', sessionKey);
  const qStr = qs.toString();
  return api(`/api/space/review/sessions/${encodeURIComponent(sessionId)}${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function analyzeReviewSession(sessionId) {
  if (isFixtureMode()) {
    const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(sessionId))
      || FIXTURE_REVIEW_STATE.sessions[0];
    found.analysis_source = 'llm_verified';
    found.review_state = found.review_state === 'pending' ? 'ready' : found.review_state;
    return {
      ok: true,
      session: { ...found, llm_ready: true },
      people: [...FIXTURE_REVIEW_STATE.people],
    };
  }
  return post(`/api/space/review/sessions/${encodeURIComponent(sessionId)}/analyze`, {});
}

export async function cleanReviewSession(sessionId, { force = false, note = '' } = {}) {
  if (isFixtureMode()) {
    const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(sessionId))
      || FIXTURE_REVIEW_STATE.sessions[0];
    const turns = Array.isArray(found.turns) ? found.turns : [];
    const scenes = ['conversation', 'media', 'transit', 'bystander'];
    found.turns = turns.map((t, i) => {
      const scene = scenes[i % scenes.length];
      const keep = scene === 'conversation' || scene === 'self_note' || scene === 'voice_input' || scene === 'unclear';
      return {
        ...t,
        clean_scene: scene,
        clean_keep: keep,
        clean_label: ({
          conversation: '正事谈话', media: '视频旁音', transit: '电车路上', bystander: '旁人闲话',
        })[scene] || scene,
      };
    });
    const kept = found.turns.filter((t) => t.clean_keep).length;
    found.clean = {
      ready: true,
      source: 'llm_clean',
      usable_summary: '夹具：已标出旁音与正事谈话',
      scenes_present: [...new Set(found.turns.map((t) => t.clean_scene))],
      kept_count: kept,
      dropped_count: Math.max(0, found.turns.length - kept),
    };
    return { ok: true, session: { ...found, llm_ready: true }, people: [...FIXTURE_REVIEW_STATE.people] };
  }
  const body = note && String(note).trim() ? { force: Boolean(force), note: String(note).trim() } : { force: Boolean(force) };
  return post(`/api/space/review/sessions/${encodeURIComponent(sessionId)}/clean`, body);
}

export async function bindReviewSpeaker(payload) {
  if (isFixtureMode()) {
    const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(payload.session_id)) || FIXTURE_REVIEW_STATE.sessions[0];
    const raw = String(payload.raw_speaker || '');
    const unbind = Boolean(payload.unbind);
    let pid = unbind ? null : (payload.person_id ? Number(payload.person_id) : null);
    let label = unbind ? raw : '我';
    const isSelf = !unbind && Boolean(payload.is_self);
    if (!unbind && !isSelf) {
      if (pid) {
        const p = FIXTURE_REVIEW_STATE.people.find((x) => x.id === pid);
        label = p ? p.name : '对方';
      } else if (payload.new_person_name) {
        pid = FIXTURE_REVIEW_STATE.people.length + 20;
        label = String(payload.new_person_name).trim();
        FIXTURE_REVIEW_STATE.people.push({ id: pid, name: label, relation: String(payload.new_person_relation || '').trim() });
      }
    }
    found.speaker_map[raw] = unbind ? { name: raw, person_id: null, is_self: false, unbound: true } : { name: label, person_id: pid, is_self: isSelf };
    found.speakers = found.speakers.map((sp) => (sp.raw_speaker === raw
      ? { ...sp, speaker_label: label, person_id: pid, is_self: isSelf, ...(unbind ? { trust: 'anon', hint_person_id: null, hint_name: '', unbound: true } : { unbound: false }) }
      : sp));
    found.turns = found.turns.map((t) => (t.raw_speaker === raw ? { ...t, speaker_label: label, person_id: pid, is_self: isSelf } : t));
    if (Array.isArray(found.speaker_stats)) found.speaker_stats = found.speaker_stats.map((st) => (st.raw_speaker === raw ? { ...st, speaker_label: label, person_id: pid, is_self: isSelf } : st));
    if (unbind && found.analysis?.self_speaker === raw) found.analysis = { ...found.analysis, self_speaker: '' };
    return { ok: true, session: { ...found, llm_ready: true }, people: [...FIXTURE_REVIEW_STATE.people] };
  }
  return post('/api/space/review/bind-speaker', payload);
}

export async function applyReviewItem(payload) {
  if (isFixtureMode()) {
    const itemKey = String(payload.item_key || '');
    const bid = FIXTURE_REVIEW_STATE.nextButlerId++;
    const stateObj = { butler_item_id: bid, status: 'done', active: true, can_undo: true, result: '已入库' };
    FIXTURE_REVIEW_STATE.butlerItems.set(bid, { scope: payload.scope, sessionId: payload.session_id, itemKey });
    if (payload.scope === 'daily') {
      FIXTURE_REVIEW_STATE.dailyApplied[itemKey] = stateObj;
    } else {
      const s = FIXTURE_REVIEW_STATE.sessions.find((x) => Number(x.id) === Number(payload.session_id)) || FIXTURE_REVIEW_STATE.sessions[0];
      s.applied_items[itemKey] = stateObj;
      s.review_state = 'reviewed';
    }
    return { ok: true, item_key: itemKey, butler_item_id: bid, can_undo: true, result: '已入库' };
  }
  return post('/api/space/review/apply-item', payload);
}

export async function undoReviewItem(butlerItemId) {
  if (isFixtureMode()) {
    let nextReviewState = null;
    const rec = FIXTURE_REVIEW_STATE.butlerItems.get(Number(butlerItemId));
    if (rec) {
      if (rec.scope === 'daily') {
        delete FIXTURE_REVIEW_STATE.dailyApplied[rec.itemKey];
      } else {
        const s = FIXTURE_REVIEW_STATE.sessions.find((x) => Number(x.id) === Number(rec.sessionId)) || FIXTURE_REVIEW_STATE.sessions[0];
        delete s.applied_items[rec.itemKey];
        if (!Object.keys(s.applied_items || {}).length) {
          s.review_state = s.analysis_source === 'llm_verified' ? 'ready' : 'pending';
        }
        nextReviewState = s.review_state;
      }
      FIXTURE_REVIEW_STATE.butlerItems.delete(Number(butlerItemId));
    }
    return { ok: true, butler_item_id: Number(butlerItemId), status: 'undone', result: '已撤销', session_review_state: nextReviewState };
  }
  return post('/api/space/review/undo-item', { butler_item_id: Number(butlerItemId) });
}

const FIXTURE_BRIEFS = [
  {
    id: 901,
    kind: '周回顾',
    on_date: '2026-11-14',
    title: '本周推进与节律周回顾',
    body: '本周主线推进稳定，重点完成了声学基线校准与复盘模块重构。\n\n- 周中睡眠略有后移，周末需回补\n- 待结清的双向承诺共 2 项',
    clean_body: '本周主线推进稳定，重点完成了声学基线校准与复盘模块重构。\n\n- 周中睡眠略有后移，周末需回补\n- 待结清的双向承诺共 2 项',
    is_making: false,
    seen_at: null,
  },
  {
    id: 902,
    kind: '自由时间',
    on_date: '2026-11-13',
    title: '自由时间手记：把零散记录串成一天',
    body: '把一天的屏幕、足迹和对话放回 00:00–24:00 的同一把标尺里看，哪些时间真花在了主线上、哪些只是惯性刷屏，一眼就能分辨。',
    clean_body: '把一天的屏幕、足迹和对话放回 00:00–24:00 的同一把标尺里看，哪些时间真花在了主线上、哪些只是惯性刷屏，一眼就能分辨。',
    is_making: true,
    seen_at: '2026-11-13T22:00:00+09:00',
    meta_lines: ['归类：自由时间制物'],
  },
];

export async function fetchReviewAudioTrends(days = 30, { signal } = {}) {
  if (isFixtureMode()) {
    return {
      ok: true,
      days: Number(days) || 30,
      summary: {
        sessions_analyzed: 2,
        total_items: 5,
        by_kind: { ja_expr: 2, my_gap: 1, cp_gap: 1, promise: 1 },
      },
      recurring_gaps: [
        { item_kind: 'ja_expr', topic: '日语表达优化', count: 2, samples: ['確認させていただきます → 確認いたします'], last_date: '2026-11-14' },
        { item_kind: 'my_gap', topic: '承诺截止时间未说死', count: 1, samples: ['尽快发给你 → 改成明晚 20:00 前'], last_date: '2026-11-14' },
      ],
      recent_sessions: [
        { session_id: 101, on_date: '2026-11-14', title: '研究讨论与参数核对', item_count: 4 },
      ],
    };
  }
  return api(`/api/space/review/audio/trends?days=${encodeURIComponent(days)}`, signal ? { signal } : {});
}

export async function fetchReviewBriefs({ kind = '全部', q = '', limit = 60, signal } = {}) {
  if (isFixtureMode()) {
    const k = String(kind || '全部');
    const query = String(q || '').trim().toLowerCase();
    const list = FIXTURE_BRIEFS.filter((b) => {
      if (k !== '全部') {
        if (k === '自由时间' ? !b.is_making : b.kind !== k) return false;
      }
      if (query) {
        const hay = `${b.title} ${b.body} ${b.on_date} ${b.kind}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
    return { ok: true, briefs: list };
  }
  const qs = new URLSearchParams({ limit: String(limit) });
  if (kind && kind !== '全部') qs.set('kind', kind);
  if (q && q.trim()) qs.set('q', q.trim());
  return api(`/api/briefs?${qs.toString()}`, signal ? { signal } : {});
}

export async function markReviewBriefSeen(id) {
  if (isFixtureMode()) {
    const b = FIXTURE_BRIEFS.find((x) => Number(x.id) === Number(id));
    if (b) b.seen_at = new Date().toISOString();
    return { ok: true };
  }
  return post(`/api/briefs/${encodeURIComponent(id)}/seen`, {});
}

export async function runReviewButlerJob(job) {
  if (isFixtureMode()) {
    return { run: 9991, status: 'done' };
  }
  return post('/api/butler/run', { job });
}

export async function cancelReviewButlerRun(runId) {
  if (isFixtureMode()) return { ok: true, status: 'cancelled' };
  return post(`/api/butler/runs/${encodeURIComponent(runId)}/cancel`, {});
}

export async function getReviewButlerRun(runId, { signal } = {}) {
  if (isFixtureMode()) return { id: Number(runId), status: 'done' };
  return api(`/api/butler/runs/${encodeURIComponent(runId)}`, signal ? { signal } : {});
}
