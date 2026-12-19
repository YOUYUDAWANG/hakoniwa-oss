// 箱庭 · 四态光学空间统一数据与反黑话适配层（space-api.js）
// 1. 严守反工程黑话铁律：剥离一切 #编号、SSE、Sealer、Zero-Trust、origin=null、Trajectory 等内部术语。
// 2. 100% 对接真实后端：/api/space/desk, /api/observatory/snapshot, /api/cellar/sheet, /api/cellar/search,
//    /api/space/presence, /api/workshop/*, /api/dev/deliverables/*, /api/sanctuary/creations*, /api/butler*, /api/music*。
// 3. 接口读不到就照实说读不到（返回里带 unavailable），不拿别的接口拼一份看起来像真数的回落（docs/backend-standard.md 规范 1）。

import { api, post, humanizeText } from '../lib.js';
import { handLabel, stateWords, checksWords, reviewWords, nameThen } from '../words.js';
import { createQueryCache } from './async-state.js';
let _fxMod = null;
const loadFixtures = () => (_fxMod ||= import('./space-fixtures.js'));
import { consumeBootstrapField, peekBootstrapViewer, primeSpaceBootstrap } from './space-loader.js';
export { nameThen, primeSpaceBootstrap, consumeBootstrapField };

const _readCache = createQueryCache({ maxEntries: 48 });
export const invalidateSpaceReadCache = (prefix = '') => _readCache.invalidate(prefix);
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hakoniwa:resource-changed', () => _readCache.invalidate());
}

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

export function normalizeWorkshopItem(w = {}, { defaultAwaiting = false } = {}) {
  const rawDeliv = w.deliverable_id ?? (w.kind === 't3_thread' ? null : w.id) ?? null;
  const delivId = rawDeliv != null && /^\d+$/.test(String(rawDeliv)) ? Number(rawDeliv) : null;
  const touchesUi = w.touches_ui !== false;
  const state = String(w.state ?? '').trim();
  const hasExplicitShort = w.state_short !== undefined || w.status_short !== undefined;
  const hasExplicitWords = w.state_words !== undefined || w.status_label !== undefined || w.state_label !== undefined;
  const rawShort = cleanSpaceCopy(w.state_short ?? w.status_short ?? '');
  const rawWords = cleanSpaceCopy(w.state_words ?? w.status_label ?? w.state_label ?? '');
  const boolOr = (a, b, fb) => (typeof a === 'boolean' ? a : (typeof b === 'boolean' ? b : fb));
  const canMerge = boolOr(w.can_merge, w.canMerge, state === 'ready');
  const canRevise = boolOr(w.can_revise, w.canRevise, ['ready', 'ready_unreviewed', 'needs_fix', 'conflict_blocked', 'failed'].includes(state));
  const canDiscard = boolOr(w.can_discard, w.canDiscard, ['ready', 'ready_unreviewed', 'needs_fix', 'conflict_blocked', 'failed', 'queued_mac'].includes(state));
  const canRequestReview = boolOr(w.can_request_review, w.canRequestReview, !canMerge && ['ready_unreviewed', 'needs_fix'].includes(state));
  const mergeBlockReason = cleanSpaceCopy(w.merge_block_reason ?? w.mergeBlockReason ?? w.status_reason ?? w.why_waiting ?? '');
  return {
    id: w.id || delivId || w.item_id,
    markToken: w.mark_token || undefined,
    kind: w.kind || (delivId ? 'deliverable' : 't3_thread'),
    deliverableId: delivId,
    t3ThreadId: String(w.t3_thread_id || '').trim(),
    environmentId: String(w.environment_id || '').trim(),
    environmentLabel: cleanSpaceCopy(w.environment_label || ''),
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
    nijikaNote: cleanSpaceCopy(w.nijika_note || ''),    // 虹夏摆这张卡时自己写的那句话
    filesCount: Number(w.files_count ?? (Array.isArray(w.files_changed) ? w.files_changed.length : 0)),
    reviewed: Boolean(w.reviewed),
    canMerge,
    canRevise,
    canDiscard,
    canRequestReview,
    mergeBlockReason,
    reviewRequestedAt: String(w.review_requested_at ?? w.reviewRequestedAt ?? ''),
    headSha: String(w.head_sha ?? w.headSha ?? ''),
    riskTier: String(w.risk_tier ?? w.riskTier ?? ''),
    riskTierLabel: cleanSpaceCopy(w.risk_tier_label ?? w.riskTierLabel ?? ''),
    reviewPolicy: (w.review_policy && typeof w.review_policy === 'object')
      ? w.review_policy
      : (w.reviewPolicy && typeof w.reviewPolicy === 'object' ? w.reviewPolicy : null),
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

// 1. 当下台面（Living Desk）加载与归一化
export async function fetchDeskState() {
  if (isFixtureMode()) return normalizeDesk((await loadFixtures()).FIXTURE_DESK);
  const primed = consumeBootstrapField('desk');
  if (primed) return normalizeDesk(primed);
  try {
    return normalizeDesk(await api('/api/space/desk'));
  } catch {
    return { ...normalizeDesk({}), unavailable: true };
  }
}

export function normalizeDesk(raw = {}) {
  const m = raw.manifest || raw.desk || raw || {};
  const compassRaw = m.lead_compass || m.compass || m.primary || null;
  const leadCompass = compassRaw ? {
    id: compassRaw.id || 'lead-1',
    markToken: compassRaw.mark_token || undefined,
    kicker: cleanSpaceCopy(compassRaw.kicker || compassRaw.tag || ''),   // 小标由她自己起；没写就不显示（原来固定写「眼下最顺手的一步」）
    title: cleanSpaceCopy(compassRaw.title || compassRaw.headline || ''),
    whyNow: cleanSpaceCopy(compassRaw.why_now || compassRaw.reason || compassRaw.summary || ''),
    // 程序兜底时后端会给 half_step_title（「已经做了的」）；只有虹夏摆的台面才叫「她先铺好的半步」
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
    markToken: c.mark_token || undefined,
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
    version: Number(raw.version ?? 1),
    canRollback: Boolean(raw.can_rollback ?? (Number(raw.version || 1) > 1)),
    mode: raw.mode || m.mode || 'flow',
    cartridge: raw.cartridge || raw.active_cartridge || '',
    reasonNote: cleanSpaceCopy(raw.reason_note || m.reason_note || ''),
    // 台面是谁摆的：'nijika'（她）、'owner'（你自己）、'system'（还没人摆，程序先放的）
    curatedBy: ['nijika', 'owner'].includes(raw.curated_by || raw.actor) ? (raw.curated_by || raw.actor) : 'system',
    updatedAt: raw.updated_at || null,
    reasonHidden: Boolean(raw.reason_hidden),   // 台面记录里那句备注他点了收起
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
    decision: '决定', atelier_work: '画桌', sanctuary_creation: '自留地', cinema_item: '放映厅',
  };
  return map[kind] || '核对原件';
}

// 他在台面上点了「做完了」（done）或「收起」（hide）
export async function markDeskCard(cardId, verdict, shown) {
  return normalizeDesk(await post('/api/space/desk/mark', {
    card_id: cardId, verdict,
    expected_version: shown.version, expected_updated_at: shown.updatedAt,
    expected_mark_token: shown.markToken,
  }));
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
export async function fetchObservatorySnapshot({ force = false } = {}) {
  if (isFixtureMode()) return normalizeObservatory((await loadFixtures()).FIXTURE_OBSERVATORY);
  return _readCache.query('obs:snapshot', async () => {
    try { return normalizeObservatory(await api('/api/observatory/snapshot')); }
    catch { return { unavailable: true, generatedAt: null }; }
  }, { ttlMs: 3000, force });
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
    const pct = rawRatio > 0 && rawRatio <= 1 ? Number((rawRatio * 100).toFixed(2)) : Number(rawRatio.toFixed(2));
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
    nextPreview: cleanSpaceCopy(p.next_preview || p.nextPreview || ''),
    failuresPreview: Array.isArray(p.failures_preview || p.failuresPreview)
      ? (p.failures_preview || p.failuresPreview).map((x) => cleanSpaceCopy(x)).filter(Boolean)
      : [],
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
  if (isFixtureMode()) return (await loadFixtures()).fixtureCellarSheet({ kind, id, label });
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
          subtitle: `${msg.from_addr || msg.sender || ''} · ${msg.date || msg.received_at || ''}`.replace(/^\s*·\s*|\s*·\s*$/g, ''),
          kind_label: '信件原件',
          body_text: msg.body || msg.body_text || msg.snippet || '',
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
    mailMessageId: String(raw.mail_message_id || raw.record?.mail_message_id || ''),
    title: cleanSpaceCopy(raw.title || fallback.label || '底册原件核对'),
    subtitle: cleanSpaceCopy(raw.subtitle || raw.meta || ''),
    kindLabel: cleanSpaceCopy(raw.kind_label || refKindLabel(fallback.kind)),
    verifiedAt: raw.verified_at || '',
    summary: cleanSpaceCopy(raw.summary || ''),
    fields: Array.isArray(raw.fields) ? raw.fields.map((f) => ({ label: cleanSpaceCopy(f.label), value: cleanSpaceCopy(f.value) })) : [],
    bodyText: cleanSpaceCopy(raw.body_text || raw.body || ''),
    unavailable: Boolean(raw.unavailable === true || (Array.isArray(raw.unavailable) && raw.unavailable.length > 0)),
    unavailableSources: Array.isArray(raw.unavailable) ? raw.unavailable.map((x) => String(x || '')).filter(Boolean) : [],
    items: Array.isArray(raw.items) ? raw.items.map((it) => ({
      id: it.id,
      kind: it.kind || fallback.kind || 'record',
      source: String(it.source || ''),
      sourceLabel: cleanSpaceCopy(it.source_label || ''),
      subKey: String(it.sub_key || ''),
      active: it.active !== false,
      mailMessageId: String(it.mail_message_id || ''),
      authStage: String(it.auth_stage || 'final'),
      bankNotice: it.bank_notice && typeof it.bank_notice === 'object' ? { ...it.bank_notice } : null,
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
  if (isFixtureMode()) return (await loadFixtures()).fixtureCreateFinanceRecord(collection, payload);
  const res = await post(`/api/c/${encodeURIComponent(collection)}`, payload || {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection } }));
  return res?.item || res;
}

export async function updateFinanceRecord(collection, id, payload) {
  if (isFixtureMode() && collection === 'transactions') return (await loadFixtures()).fixtureUpdateFinanceRecord(collection, id, payload);
  const res = await post(`/api/c/${encodeURIComponent(collection)}/${encodeURIComponent(id)}`, payload || {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return res?.item || res;
}

export async function deleteFinanceRecord(collection, id) {
  if (isFixtureMode() && collection === 'transactions') return (await loadFixtures()).fixtureDeleteFinanceRecord(collection, id);
  const res = await post(`/api/c/${encodeURIComponent(collection)}/${encodeURIComponent(id)}/delete`, {});
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return res;
}

/** 底册速查。成功：{ unavailable:false, items }；读不到：{ unavailable:true, items:[] }。
 * 不再在失败时回落到 /api/search 拼一份空结果，装作「没找到」（backend-standard 规范 1）。 */
export async function searchCellar(query, kind = 'all', signal) {
  const mapItem = (it) => ({
    id: it.id, work_id: it.work_id || 0, slug: it.slug || '',
    kind: it.kind || 'record',
    kindLabel: cleanSpaceCopy(it.kind_label || refKindLabel(it.kind)),
    title: cleanSpaceCopy(it.title || it.summary || ''),
    subtitle: cleanSpaceCopy(it.subtitle || it.snippet || ''),
    at: it.at || it.created_at || '',
    date: it.date || '',   // 日程、日记、经历：那一天（用户时区），点了翻到日历那天
  });
  if (isFixtureMode()) return (await loadFixtures()).fixtureSearchCellar(query, kind);
  const cacheKey = `cellar:${kind}:${query || ''}`;
  if (!signal && _readCache.peek(cacheKey)) return _readCache.peek(cacheKey);
  try {
    const raw = await api(`/api/cellar/search?${new URLSearchParams({ q: query || '', kind })}`, signal ? { signal } : {});
    const arr = Array.isArray(raw?.items) ? raw.items : (Array.isArray(raw) ? raw : []);
    const unavailableSources = Array.isArray(raw?.unavailable) ? raw.unavailable.map((x) => String(x || '')).filter(Boolean) : [];
    const out = { unavailable: raw?.unavailable === true, unavailableSources, items: arr.map(mapItem) };
    if (!out.unavailable && !unavailableSources.length) void _readCache.query(cacheKey, () => out, { ttlMs: 6000, force: true });
    return out;
  } catch (err) { if (err?.name === 'AbortError') throw err; return { unavailable: true, unavailableSources: [], items: [] }; }
}

// ============================================================================
// 4. 自留地（Sanctuary）与众编码手工坊（Workshop）API
// ============================================================================
export async function fetchSanctuaryCreations({ force = false } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).FIXTURE_SANCTUARY_LIST;
  return _readCache.query('sanc:list', async () => {
    try { const list = await api('/api/sanctuary/creations'); return Array.isArray(list) ? list : (Array.isArray(list?.items) ? list.items : []); }
    catch (err) { return Object.assign([], { unavailable: true, error: err?.message || '自留地暂时读不到' }); }
  }, { ttlMs: 8000, force });
}

export async function setCreationPlacement(id, placement) {
  const result = await api(`/api/sanctuary/creations/${encodeURIComponent(id)}`, {
    method: 'PATCH', headers: {'Content-Type':'application/json'}, body:JSON.stringify({placement}),
  });
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed'));
  return result;
}

export async function fetchSavedCreations() {
  if (isFixtureMode()) return (await fetchSanctuaryCreations()).filter(c => c.user_heart);
  return _readCache.query('sanc:saved', () => api('/api/sanctuary/creations?saved=1&limit=200'), {ttlMs: 8000});
}

export async function fetchSanctuaryDetail(idOrSlug, { previous = false } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureSanctuaryDetail(idOrSlug);
  return api(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}${previous ? '?preview=previous' : ''}`);
}

export async function markSanctuarySeen(idOrSlug) {
  if (isFixtureMode()) return { ok: true };
  return post(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/seen`, {}).catch(() => ({ ok: false }));
}

export async function toggleSanctuaryHeart(idOrSlug, heart, shelf_area) {
  const item = isFixtureMode() ? { ok: true, user_heart: heart, shelf_area }
    : await post(`/api/sanctuary/creations/${encodeURIComponent(idOrSlug)}/heart`, { heart, shelf_area });
  _readCache.invalidate('sanc:');
  window.dispatchEvent(new CustomEvent('hakoniwa:shelf-change', {detail: {id: item.id}}));
  return item;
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
  if (isFixtureMode()) return (await loadFixtures()).FIXTURE_CURTAIN;
  const res = await api(`/api/dev/deliverables/${encodeURIComponent(deliverableId)}/detail`);
  return { deliverable: res?.deliverable || null, diff: res?.diff || '', events: [], events_count: 0 };
}

export async function actOnDeliverable(deliverableId, action, payload = {}) {
  if (isFixtureMode()) {
    return {
      ok: true,
      state: action === 'merge' ? 'merging' : action === 'request-review' ? 'ready_unreviewed' : 'revising',
    };
  }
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

  const endDate = endAt ? toValidDate(endAt) : null;
  if (isAllDay) return dayDiff < 0 && endDate && endDate > nowDate ? '今天全天' : `${dayWord}全天`;
  const clock = `${tp.hour}:${tp.minute}`;
  if (dayDiff < 0 && endDate && endDate > nowDate) {
    const ep = tokyoCalendarParts(endDate);
    return ep.dayIndex === np.dayIndex ? `进行中 · 至 ${ep.hour}:${ep.minute}` : '进行中';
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

// 全天日程的结束时间是排他边界。只知道起日的旧记录不能跨日续算。
function allDayInWindow(item, nowMs, todayIndex, maxDaysAhead) {
  if (item.endMs != null && item.endMs <= Math.max(item.startMs, nowMs)) return false;
  const diff = tokyoCalendarParts(new Date(item.startMs)).dayIndex - todayIndex;
  return diff <= maxDaysAhead && (diff >= 0 || item.endMs != null);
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
      if (item.allDay) return allDayInWindow(item, nowMs, np.dayIndex, 1);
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
      if (item.allDay) return allDayInWindow(item, nowMs, np.dayIndex, 7);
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
  const dismissedWhispers = (Array.isArray(safe.dismissed_whispers) ? safe.dismissed_whispers
    : (Array.isArray(safe.dismissedWhispers) ? safe.dismissedWhispers : [])).map((k) => String(k || '').trim()).filter(Boolean);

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
    calendarSource: String(safe.calendar_source || safe.calendarSource || ''),
    renewalSource: String(safe.renewal_source || safe.renewalSource || ''),
    dismissedWhispers,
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
    key: String(raw.key || ''),
    label: cleanSpaceCopy(String(raw.label || '').trim()) || '到期',
    title,
    date: String(raw.date || ''),
    daysLeft,
    whenText: DUE_WHEN[daysLeft] || `${daysLeft} 天后`,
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
    dismissedWhispers: [],
    healthHighlights: [],
    healthGroups: [],
  };
}

/** 获取陪伴脉搏聚合数据（日程、她在想什么、心愿好价、32 类健康指标）。
 * 失败时仍返回空脉搏（不阻塞观测台等），但带 unavailable=true，台面据此说「近况读不到」而不是装没事。 */
export async function fetchCompanionPulse({ now = new Date() } = {}) {
  if (isFixtureMode()) return normalizeCompanionPulse((await loadFixtures()).buildFixtureCompanionPulse(now), { now, isViewer: _viewerDetected });
  const primed = consumeBootstrapField('companion_pulse');
  if (primed) {
    const pv = peekBootstrapViewer();
    if (pv !== null) _viewerDetected = pv;
    return normalizeCompanionPulse(primed, { now, isViewer: _viewerDetected });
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

function rethrowWithViewerDetect(err) {
  const msg = String(err?.message || '');
  if (msg.includes('只读') || msg.includes('read_only') || msg.includes('403')) _viewerDetected = true;
  throw err;
}

/** 一键撤回本地新增的日程项：POST /api/space/schedule/undo {"undo_item_id": <number>} */
export async function undoSchedule(undoItemId) {
  const numId = Number(undoItemId);
  if (!Number.isFinite(numId) || numId <= 0) throw new Error('无效的日程撤回编号');
  if (isFixtureMode()) return (await loadFixtures()).fixtureUndoSchedule(numId);
  try { return await post('/api/space/schedule/undo', { undo_item_id: numId }); } catch (err) { rethrowWithViewerDetect(err); }
}

/** 收起台面低语提醒（快到期/近期日程/好价）：POST /api/space/whisper/dismiss */
export async function dismissDeskWhisper(key, { expiresAt = null } = {}) {
  const clean = String(key || '').trim();
  if (!clean) throw new Error('无效的提醒标识');
  if (isFixtureMode()) return (await loadFixtures()).fixtureDismissWhisper(clean);
  const payload = expiresAt ? { key: clean, expires_at: expiresAt } : { key: clean };
  try { return await post('/api/space/whisper/dismiss', payload); } catch (err) { rethrowWithViewerDetect(err); }
}

/** 收起「她在想什么」里的一条挂念（静音归档）：POST /api/heart/concerns/<id> {"mark": "mute"} */
export async function dismissNijikaThought(concernId) {
  const numId = Number(concernId);
  if (!Number.isFinite(numId) || numId <= 0) throw new Error('无效的挂念编号');
  if (isFixtureMode()) return (await loadFixtures()).fixtureDismissThought(numId);
  try { return await post(`/api/heart/concerns/${numId}`, { mark: 'mute' }); } catch (err) { rethrowWithViewerDetect(err); }
}

// ============================================================================
// 8. 全景个人日历与双向同步（Panoramic Calendar + CalDAV / Google Sync）
// ============================================================================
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

export async function fetchPanoramicCalendar({ month = '', selected = '' } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).buildFixturePanoramicCalendar({ month, selected });
  const qs = new URLSearchParams();
  if (month) qs.set('month', month);
  if (selected) qs.set('selected', selected);
  const qStr = qs.toString();
  return api(`/api/space/calendar${qStr ? `?${qStr}` : ''}`);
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
export async function createCalendarEvent(payload) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureCreateCalendarEvent(payload);
  return post('/api/space/calendar/events', payload);
}

export async function updateCalendarEvent(id, payload) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureUpdateCalendarEvent(id, payload);
  return api('/api/space/calendar/events', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...payload, id }),
  });
}

/** scope：one 只这一次 / following 这一次和以后的 / all 整串（不是一串里的只看 one） */
export async function deleteCalendarEvent(id, { scope = 'one', occurrenceStart = '' } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureDeleteCalendarEvent(id, scope);
  const occ = occurrenceStart ? `&occurrence_start=${encodeURIComponent(occurrenceStart)}` : '';
  return api(`/api/space/calendar/events?id=${encodeURIComponent(id)}&scope=${encodeURIComponent(scope)}${occ}`, { method: 'DELETE' });
}

export async function triggerCalendarSync() {
  if (isFixtureMode()) return { ok: true, result: { 'me@example.com': { pushed: 0, new: 0, updated: 0 } } };
  return post('/api/space/calendar/sync', {});
}

export async function requestCaldavToken({ rotate = false } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureRequestCaldavToken(rotate);
  return post('/api/space/calendar/caldav-token', { rotate });
}

// ============================================================================
// 复盘模块（一日复盘 + 录音复盘，2026-11-14）
// ============================================================================

export async function fetchDailyReview({ date = '', refresh = false, signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).buildFixtureDailyReview(date || '2026-11-14');
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (refresh) qs.set('refresh', '1');
  const qStr = qs.toString();
  return api(`/api/space/review/daily${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

// 日页手账：过去定稿封存的那一份，或今天/近期尚未定稿的实时汇集（原话、日记、听的歌、足迹、画作等）
export async function fetchDayPage({ date = '', signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureFetchDayPage(date);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  const qStr = qs.toString();
  return api(`/api/day-page${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function fetchReviewFootprints({ date = '', days = 1, signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).buildFixtureFootprintsReview(date || '2026-11-14', days);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (days && Number(days) > 1) qs.set('days', String(days));
  const qStr = qs.toString();
  return api(`/api/space/review/footprints${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function fetchReviewRhythm({ date = '', days = 14, signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).buildFixtureRhythmReview(date || '2026-11-14', days);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (days) qs.set('days', String(days));
  const qStr = qs.toString();
  return api(`/api/space/review/rhythm${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function fetchReviewSessions({ date = '', signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureFetchReviewSessions(date);
  const qs = date ? `?date=${encodeURIComponent(date)}` : '';
  return api(`/api/space/review/sessions${qs}`, signal ? { signal } : {});
}

// 声纹确认页：还没认的声音（各带三段试听）和认过的
export async function fetchReviewVoices() {
  if (isFixtureMode()) return (await loadFixtures()).fixtureVoicesPack();
  return api('/api/space/review/voices');
}

// 点了这个声音是谁。payload.as：self 是我 / person（person_id 或 new_person_name）/ noise 环境声或广播 / unknown 不认识 / pending 放回待认
export async function confirmReviewVoice(voiceId, payload) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureConfirmReviewVoice(voiceId, payload);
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
  if (isFixtureMode()) return (await loadFixtures()).fixtureFetchReviewSessionDetail(sessionId);
  const qs = new URLSearchParams();
  if (date) qs.set('date', date);
  if (sessionKey) qs.set('session_key', sessionKey);
  const qStr = qs.toString();
  return api(`/api/space/review/sessions/${encodeURIComponent(sessionId)}${qStr ? `?${qStr}` : ''}`, signal ? { signal } : {});
}

export async function bindReviewSpeaker(payload) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureBindReviewSpeaker(payload);
  return post('/api/space/review/bind-speaker', payload);
}

export async function applyReviewItem(payload) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureApplyReviewItem(payload);
  return post('/api/space/review/apply-item', payload);
}

export async function undoReviewItem(butlerItemId) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureUndoReviewItem(butlerItemId);
  return post('/api/space/review/undo-item', { butler_item_id: Number(butlerItemId) });
}

export async function fetchReviewAudioTrends(days = 30, { signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureFetchReviewAudioTrends(days);
  return api(`/api/space/review/audio/trends?days=${encodeURIComponent(days)}`, signal ? { signal } : {});
}

export async function fetchReviewBriefs({ kind = '全部', q = '', limit = 60, signal } = {}) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureFetchReviewBriefs({ kind, q });
  const qs = new URLSearchParams({ limit: String(limit) });
  if (kind && kind !== '全部') qs.set('kind', kind);
  if (q && q.trim()) qs.set('q', q.trim());
  return api(`/api/briefs?${qs.toString()}`, signal ? { signal } : {});
}

export async function markReviewBriefSeen(id) {
  if (isFixtureMode()) return (await loadFixtures()).fixtureMarkReviewBriefSeen(id);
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
