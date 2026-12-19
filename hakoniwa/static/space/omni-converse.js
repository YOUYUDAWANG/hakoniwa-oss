// 底部共鸣对话舱（omni-converse.js）
// 设计准则：
// - 严格安放于三段式视口骨架第 3 行（grid-row: 3），物理上绝不悬浮遮挡第 2 行舞台的任何卡片或文字！
// - 常态保持克制单行胶囊（虹夏头像 + 实时同看/同听上下文签 + 自然输入框 + 「整页」入口 + 发送键）；
// - 发送或展开记录时，在舱体上方浮出可按 Esc 收起的半透对话卷轴。
// - 2026-11-16（计划阶段 2.2）：和整页对话是同一份对话，走 /api/chat/bubble。30 分钟内说过话就接着那一段，否则新开；
//   他在看哪一页、哪个东西只作这句话的附带信息，不再按页面话题切出一段段对话。用户 ref「用入口来区分形态吧 不要强行融合」：
//   气泡和整页是两个入口、两种样子，底下是同一份。
// - 2026-11-22（需求：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）：气泡是这段对话的小窗。
//   两边认同一个「当前这一段」（GET /api/chat/current：他最后说过话的那一段）；往上滚或点「前面 N 句」能看前几轮；
//   她给的选项卡就地点；她先开口的那一句在这里展开、直接回。两个入口照旧分开，没有融成一个面（ref）。

import { el, api, toast } from '../lib.js';
import { renderChatBody } from '../views/chat-core.js';
import { createConversationDraft, createDraftComposer } from './conversation-draft.js';
import { createDeskKitWidget, isDeskKitCreation } from './desk-kit-widget.js';
import { fetchSanctuaryDetail } from './space-api.js';
import { spIcon } from './space-icons.js';
import { cleanSpaceCopy, isFixtureMode } from './space-api.js';
import { attachmentHref, decisionLabel, waitedWords, ordinaryChoice, visibleMultiChoice, boundedChoiceDisplay } from './converse-core.js';
import { openSecretModal, openChoiceModal, openApprovalModal } from './chat-interact-modal.js';
import { createPlaceMapCard, normalizePlaceMapCard } from './place-map.js';


import { readSseResponse } from './chat-sse.js';

/** 读 /api/chat 的事件流（SSE）：每来一条事件调 onEvent(名字, 数据)。不是 200 时按服务端的说明抛错（带 status）。 */
async function streamPost(url, body, onEvent, signal) {
  const res = await fetch(url, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    ...(signal ? { signal } : {}),
  });
  return readSseResponse(res, onEvent);
}

/** 续接已在后台生成中的 assistant 消息事件流（GET /api/chat/messages/:id/events?after=N），不重发、不重启回复。 */
async function streamGet(url, onEvent, signal) {
  const res = await fetch(url, {
    method: 'GET',
    credentials: 'same-origin',
    ...(signal ? { signal } : {}),
  });
  return readSseResponse(res, onEvent);
}

/** 最小差量同步子节点：已有且位置正确的节点原地不动，绝不因 replaceChildren 触发整列卸载与 CSS 入场动画重播。 */
function syncChildren(parent, desired) {
  if (!parent || !parent.children || typeof parent.insertBefore !== 'function') {
    parent?.replaceChildren?.(...desired);
    return;
  }
  const keep = new Set(desired);
  for (const child of [...parent.children]) {
    if (!keep.has(child)) child.remove();
  }
  for (let i = 0; i < desired.length; i += 1) {
    const node = desired[i];
    const cur = parent.children[i];
    if (cur !== node) parent.insertBefore(node, cur || null);
  }
}

/** 一条消息里给人看的字（图、文件写成一个小标记；助手附带的图片改由缩略图渲染） */
function partsText(parts = [], { omitImages = false } = {}) {
  return parts.map((p) => (p.type === 'text' ? p.text || '' : p.type === 'image' ? (omitImages ? '' : '〔图片〕') : p.type === 'file' ? `〔附件：${p.name || ''}〕` : ''))
    .filter(Boolean).join('\n').trim();
}
// 插话属于本人，不混进她的 Markdown，也不从没有 missed 推断采纳或交接。
const steersOf = (parts = []) => parts
  .filter(p => p?.type === 'steer' && typeof p.text === 'string' && p.text.trim())
  .map(p => ({ text: p.text, missed: p.missed === true }));
const imagesOf = (parts = []) => parts
  .filter((p) => p?.type === 'image' && typeof p.file_id === 'string' && p.file_id)
  .map((p) => ({ file_id: p.file_id, name: String(p.name || '截图') }));

/** 她做的作品（parts 里的 page）：气泡上给「打开作品」 */
const creationsOf = (parts = []) => parts.filter((p) => p.type === 'page' && p.slug).map((p) => ({ kind: 'creation', id: p.slug }));
/** 她写过的页面（goto）和她答话里点到的地方（mention）：气泡上给「去看看」，点了才去，不自己跳 */
const PLACE_KEYS = ['date', 'slug', 'id', 'tab', 'track', 'lens', 'work_id', 'version_id', 'message_id', 'account', 'thread_id', 'env_id', 'session_id', 'item_id', 'project', 'play', 'item', 'bring', 'q'];
const placesOf = (parts = []) => {
  const seen = new Set();
  const out = [];
  for (const p of parts) {
    if (!((p?.type === 'goto' || p?.type === 'mention') && typeof p.page === 'string')) continue;
    const item = { page: p.page, label: p.label || p.page };
    for (const k of PLACE_KEYS) if (p[k] != null && p[k] !== '') item[k] = p[k];
    const sig = JSON.stringify({ ...item, label: undefined });
    if (seen.has(sig)) continue;
    seen.add(sig);
    out.push(item);
  }
  return out;
};
/** 她给的选项卡（parts 里的 widget）：气泡里就地点（单选 / 多选 / 多题问卷弹窗），不用去整页 */
const widgetsOf = (parts = []) => parts
  .filter((p) => p.type === 'widget' && typeof p.id === 'string' && (Array.isArray(p.options) || Array.isArray(p.questions)))
  .map((p) => ({
    id: p.id,
    prompt: String(p.prompt || ''),
    help_text: String(p.help_text || ''),
    mode: p.mode || (Array.isArray(p.questions) && p.questions.length ? 'form' : 'single'),
    presentation: p.presentation || 'inline',
    allow_custom: p.allow_custom === true,
    ...(p.required === false ? { required: false } : {}),
    min_select: p.required === false ? 0 : Math.max(1, Number(p.min_select || 1)),
    state: p.state || 'open',
    chosen: String(p.chosen || ''),
    ...(p.discussed ? { discussed: true } : {}),
    ...(p.relayed_consent_id ? { relayed_consent_id: true } : {}),
    ...(p.t3_target && typeof p.t3_target === 'object' ? { t3_target: p.t3_target } : {}),
    options: (Array.isArray(p.options) ? p.options : []).filter((o) => o && o.value != null).map((o) => ({
      value: String(o.value), label: String(o.label || o.value), style: o.style || '',
      description: String(o.description || ''), recommended: Boolean(o.recommended),
    })),
    ...(Array.isArray(p.questions) && p.questions.length ? { questions: p.questions } : {}),
  }));
const secretsOf = (parts = []) => parts
  .filter((p) => p.type === 'secret_request' && typeof p.id === 'string' && typeof p.name === 'string')
  .map((p) => ({
    id: p.id, name: p.name, label: String(p.label || p.name), description: String(p.description || ''),
    placeholder: String(p.placeholder || ''), url: String(p.url || ''), multiline: Boolean(p.multiline),
    allow_save: p.allow_save !== false, default_save: Boolean(p.default_save), in_vault: Boolean(p.in_vault),
    saved_to_vault: Boolean(p.saved_to_vault), state: p.state || 'open',
  }));
const suggestionsOf = (parts = []) => parts
  .filter((p) => p.type === 'suggestions' && Array.isArray(p.items) && (p.state || 'open') === 'open')
  .map((p) => ({ id: p.id || 'sug', state: p.state || 'open', items: p.items }));
const placeMapsOf = (parts = []) => parts
  .filter((p) => p && p.type === 'place_map')
  .map((p) => (normalizePlaceMapCard(p) ? p : null))
  .filter(Boolean);
// 与整页 Ops 同源：只认这次快照里直接记下/撤销的事项，不用工具名、派单或待拍板推断完成。
// 小窗仅摆最近一条，下一份快照撤回或清空时也随之消失。
function receiptOf(parts = []) {
  const rows = parts.flatMap(p => p?.type === 'items' && Array.isArray(p.items) ? p.items : [])
    .filter(it => Number.isInteger(it?.id) && (it.state === 'done' || it.state === 'undone') && typeof it.title === 'string' && it.title.trim());
  const last = rows.at(-1);
  if (!last) return '';
  const rest = rows.length > 1 ? `（另有 ${rows.length - 1} 条记录）` : '';
  return `${last.state === 'undone' ? '已撤销' : '已记下'}：${last.title.trim()}${rest}`;
}
// 工坊启动与本轮回复是两件事。只显示服务端核过的终帧回执，不从步骤标签、回复或跳转推测。
function workshopReceiptOf(parts = []) {
  const receipt = parts.find(p => p?.type === 'tool')?.workshop_receipt;
  return typeof receipt === 'string' ? receipt.trim() : '';
}
const approvalsOf = (parts = []) => {
  const out = [];
  const seen = new Set();
  for (const p of parts) {
    if (p.type === 'approval' && typeof p.item_id === 'number') {
      seen.add(p.item_id);
      out.push({
        id: p.item_id, title: String(p.title || '待拍板'), kind: String(p.kind || ''),
        did: String(p.did || ''), why: String(p.why || ''), due: p.due || null,
        high_risk: Boolean(p.high_risk), options: Array.isArray(p.options) ? p.options : [],
        state: p.state || 'open', result: String(p.result || ''),
      });
    }
  }
  for (const p of parts) {
    if (p.type === 'items' && Array.isArray(p.items)) {
      for (const it of p.items) {
        if (it && typeof it.id === 'number' && it.state === 'ask' && !seen.has(it.id)) {
          seen.add(it.id);
          out.push({
            id: it.id, title: String(it.title || '待拍板'), kind: String(it.kind || ''),
            did: String(it.did || ''), due: it.due || null,
            high_risk: Boolean(it.high_risk), options: Array.isArray(it.options) ? it.options : [],
            state: 'open', result: '',
          });
        }
      }
    }
  }
  return out;
};
const secretSentOf = (parts = []) => parts.filter((p) => p.type === 'secret_sent' && typeof p.label === 'string');
const SECRET_RECEIPT_RE = /^已安全递交密钥「[^」]*」（[^）]*）。(?:请接着往下处理。)?\s*/;

const FIXTURE_TURNS = [
  {
    role: 'user',
    text: '帮我盯一下下周三及川研发表的准备节奏，别漏了干事邮件里的要求。',
    at: '10:15',
  },
  {
    role: 'nijika',
    text: '放心交给我！佐藤干事那封信我已经核对过了，你是第 3 顺位（15 分钟发表 + 5 分钟提问），教室有 USB-C 直连线。我已经把消融实验三列对照表铺在台面手稿夹里啦，下午顺着填完就能定稿~',
    at: '10:15',
  },
];

// 保留用户与虹夏原话（含换行、代码、编号），不再用正则改写对话文本
const cleanTalk = (raw) => String(raw ?? '').trim();

/** 对话里存着的一条消息 → 气泡里的一句 */
const turnOf = (m) => {
  if (m.role === 'user') {
    const ss = secretSentOf(m.parts);
    const raw = cleanTalk(partsText(m.parts));
    return {
      id: m.id, role: 'user',
      text: ss.length ? raw.replace(SECRET_RECEIPT_RE, '').trim() : raw,
      secretSent: ss,
    };
  }
  const streaming = m.status === 'streaming';
  const imgs = imagesOf(m.parts);
  const rawBody = cleanTalk(partsText(m.parts, { omitImages: imgs.length > 0 }));
  return {
    id: m.id, role: 'nijika',
    text: streaming ? (rawBody || '正在想…') : cleanTalk(rawBody || m.error || (m.status === 'stopped' ? '（这一轮停下了）' : '')),
    pending: streaming,
    thinking: streaming && !rawBody,
    tone: m.status === 'failed' ? 'failed' : m.status === 'stopped' ? 'stopped' : 'ok',
    cardFollowup: m.card_followup || m.dispatch_check, steers: steersOf(m.parts),
    images: imgs, receipt: receiptOf(m.parts), workshopReceipt: workshopReceiptOf(m.parts),
    creations: creationsOf(m.parts), places: placesOf(m.parts), placeMaps: placeMapsOf(m.parts), widgets: widgetsOf(m.parts),
    secrets: secretsOf(m.parts), suggestions: suggestionsOf(m.parts), approvals: approvalsOf(m.parts),
    mark: m.status === 'done' ? (m.mark || null) : undefined,   // 他在这句话上点的：got 懂我 / missed 没懂 / dont 别发这种；undefined 是这句不能点
  };
};
// 她说的每一句话都能点一下告诉她落没落到心里（2026-11-22，后端 hakoniwa/growth.py；整页对话里是同一组词）
const MARK_WORDS = [['got', '懂我'], ['missed', '没懂'], ['dont', '别发这种']];
const WINDOW_TURNS = 24;   // 小窗里最多往上看这么多句；再早的到整页对话去翻

// The chat owns the mount; detaching a turn also disposes the kit timer.
if (globalThis.customElements && !customElements.get('hk-inline-kit')) {
  customElements.define('hk-inline-kit', class extends HTMLElement {
    async connectedCallback() {
      const generation = this.generation = Symbol();
      try {
        const creation = await fetchSanctuaryDetail(this.dataset.slug);
        if (this.generation !== generation || !this.isConnected || creation.slug !== this.dataset.slug ||
            !isDeskKitCreation(creation)) return;
        this.widget = createDeskKitWidget(creation, {onAskNijika: this.onAsk});
        this.replaceChildren(this.widget.root);
      } catch { /* The normal open-creation action remains available. */ }
    }
    disconnectedCallback() {
      this.generation = null;
      this.widget?.dispose();
      this.widget = null;
    }
  });
}

if (globalThis.customElements && !customElements.get('hk-place-map')) {
  customElements.define('hk-place-map', class extends HTMLElement {
    connectedCallback() {
      if (!this.card) return;
      this.mapView = createPlaceMapCard(this.card, { compact: true, toast });
      if (this.mapView) this.replaceChildren(this.mapView.root);
    }
    disconnectedCallback() {
      this.mapView?.destroy();
      this.mapView = null;
    }
  });
}

export function createOmniConverse({ onRunFinished = null, onOpenPage = null, getSceneContext = () => null, isSideDocked = () => false, draft = createConversationDraft() } = {}) {
  let presenceLabel = '同看 · 台面';
  let activeTopic = null; // { area, title, prompt }
  let drawerOpen = false;
  let sending = false;
  let turns = isFixtureMode() ? [...FIXTURE_TURNS] : [];
  let loadedHistory = false;
  let chatThread = null;    // 接着哪一段对话（整页对话里的同一段）；null = 下一句新开一段
  let chatTitle = '';
  let freshNext = false;    // 点了「新的一段」：下一句不接最近那段
  let pagePreferredThread = null; // 刚离开整页对话时记住它开着的那一段，下次呼出气泡优先接住
  let showEarlier = false;  // 往上看前几轮（这段对话的小窗）；收起气泡就回到只摆眼前这一来一回
  let waitTimer = null;
  let fixtureTimer = null;
  let activeAssistantId = null;   // 这一轮 assistant 消息 id（start 事件带来），用来 POST /stop
  let activeStreamAbort = null;   // 气泡切去整页时静默断开本地 SSE 消费（绝不取消服务端生成）
  let streamDetached = false;
  let startReadyPromise = null;
  let cancelPendingPost = null; // 已提交但尚无编号时，停止意图只留在那条流上。
  let stopHook = null;            // 夹具模式下临时挂上的停下逻辑
  let abortSend = false;          // 回车后、start/stopHook 还没就绪时按 Esc：先本地停住，别只 toast 却一直 sending
  let cancelUnsent = null;        // 只指向当前尚未提交的普通消息
  let explicitContext = null;
  let explicitSceneKey = '';
  const WORKSHOP_OVERVIEW_KEY = 'workshop:';
  const workshopDrafts = new Map();
  let activeWorkshopKey = '';
  let dismissedWorkshopKey = '';
  let restoringDraft = false;
  let swappingWorkshopDraft = false;
  let syncingScene = false;
  function markTurnStopped(pending = turns.findLast((t) => t.pending)) {
    if (pending) {
      pending.text = '尚未确认送达，也未确认停止。';
      pending.pending = false;
      pending.thinking = false;
      pending.tone = '';
    }
    sending = false;
    activeAssistantId = null;
    draft.update({ busy: false });
    // 停答后下一键 Esc 应直接「收起」说话栏（提示文案如此）；若抽屉还开着会先被当成一层，要多按一次，别扭
    if (drawerOpen) toggleHistory(false);
    renderStream();
    syncIdleHint();
    input.focus();
  }
  function toastStopOutcome(res) {
    if (res?.status === 'stopping') {
      toast(res?.detail || '已发出停止指令，正在等待后台安全停下…');
    } else if (res?.stopped === false && res?.status === 'done') {
      toast(res?.detail || '这一轮已完成，已保留完整回答');
    } else if (res?.stopped === false && res?.status === 'failed') {
      toast(res?.detail || '这一轮已结束，已保留原始状态');
    }
  }
  async function stopCurrent() {
    if (!sending) return;
    if (cancelUnsent) { cancelUnsent(); return; }
    abortSend = true;
    if (stopHook) { await stopHook(); return; }
    const mid = activeAssistantId;
    if (!mid) {
      // 实测：回车后立刻 Esc 时 stopHook / assistant id 还没挂上，旧逻辑只 toast「稍等」却一直 sending，再按 Esc 也收不掉对话栏
      cancelPendingPost?.();
      markTurnStopped();
      return;
    }
    const owner = activeStreamAbort;
    try {
      const res = await api(`/api/chat/messages/${mid}/stop`, { method: 'POST' });
      if (owner !== activeStreamAbort) return;
      toastStopOutcome(res);
      // 流结束的 finally 还会清 sending；这里先收抽屉，让下一键 Esc 直接收说话栏
      if (drawerOpen) toggleHistory(false);
      syncIdleHint();
    } catch (err) {
      toast(err?.message || '没停下来', 'error');
    }
  }
  function contextFields(ctx) {
    // 他在看哪一页、哪个东西：不再按它切出一段段对话（计划阶段 2.2），但从这一页的话题说的那一句照旧隔离：
    // 她只围绕这一页答，不读无关的日记、健康、位置（2026-11-16 需求：「同一段，那句照旧隔离」）
    if (!ctx) return {};
    const baseFocus = ctx.focus ? { ...ctx.focus } : { app_label: ctx.area, title: ctx.title };
    const summary = typeof ctx.context === 'string' ? ctx.context.trim() : '';
    if (summary && !baseFocus.summary) baseFocus.summary = summary.slice(0, 400);
    return {
      scope: { ...(ctx.scope || { area: ctx.area || 'desk', object: ctx.title || '' }) },
      focus: baseFocus,
    };
  }

  function scopeKeyOf(ctx) {
    const sc = contextFields(ctx).scope;
    return sc ? JSON.stringify(sc) : '';
  }

  // 空白时点掉的书/歌引用，仅在这个输入栏等下一笔；显式重选或换对象仍按新来源。
  let removedSceneKey = null;
  const removedHere = scene => removedSceneKey !== null && removedSceneKey === scopeKeyOf(scene);
  function useContext(ctx) {
    removedSceneKey = null;
    const { scope, focus } = contextFields(ctx);
    const hideWorkshopOverviewTopic = ctx?.scope?.area === 'workshop' && !workshopThread(ctx);
    draft.update({
      topic: (!hideWorkshopOverviewTopic && ctx?.title) ? { area: cleanSpaceCopy(ctx.area), title: cleanSpaceCopy(ctx.title) } : null,
      scope, focus,
    });
    const title = focus?.title || ctx?.title;
    input.placeholder = scope?.area === 'music' ? `聊《${title || '这首歌'}》…` : scope?.area === 'atelier' ? `想怎么改《${title || '这张画'}》…` : '说点什么…';
  }

  let keepUnscoped = false; // 拒绝页面模板时，旧稿可能已手动移除引用。
  const hasDraft = () => Boolean(draft.state.text || draft.state.files.length || draft.state.uploading);
  const deskItem = ctx => ctx?.scope?.area === 'desk' && /^item:[1-9]\d*$/.test(ctx.scope.object);
  const isSong = ctx => ctx?.scope?.area === 'music' && ctx.focus?.kind === 'song'
    && ctx.focus.id && ctx.focus.id === ctx.scope.object;
  const workshopThread = ctx => ctx?.scope?.area === 'workshop' && Boolean(String(ctx.scope.object || '').trim());
  const bindsObject = ctx => deskItem(ctx) || isSong(ctx) || ['mail', 'review', 'books'].includes(ctx?.scope?.area) || workshopThread(ctx);
  function workshopSlotKey(ctx) {
    if (ctx?.scope?.area !== 'workshop') return '';
    if (!workshopThread(ctx)) return WORKSHOP_OVERVIEW_KEY;
    const envId = String(ctx?.focus?.env_id || ctx?.focus?.environment_id || '').trim();
    return JSON.stringify(['thread', envId, String(ctx.scope.object).trim()]);
  }
  function workshopBareId(key) {
    if (!key || key === WORKSHOP_OVERVIEW_KEY) return null;
    try {
      const parsed = JSON.parse(key);
      if (Array.isArray(parsed) && parsed[0] === 'thread') {
        const envId = String(parsed[1] || '');
        const obj = String(parsed[2] || '');
        const bare = envId && obj.startsWith(`${envId}:`) ? obj.slice(envId.length + 1) : obj;
        return { envId, obj, bare };
      }
    } catch { /* ignore */ }
    return null;
  }
  function keepDraftScope(ctx) {
    if (!hasDraft()) return removedHere(ctx);
    return keepUnscoped || draft.state.scope?.area === 'calendar'
      || ctx?.scope?.area === 'calendar' || bindsObject(draft.state);
  }
  function saveWorkshopDraft(key) {
    if (!key) return;
    if (!hasDraft() && explicitContext?.focus?.domain !== 'workshop_quote') {
      workshopDrafts.delete(key);
      return;
    }
    const bag = typeof draft.swapAttachmentBag === 'function'
      ? draft.swapAttachmentBag({ files: [], notes: [], uploading: 0 })
      : { files: [...(draft.state.files || [])], notes: [...(draft.state.notes || [])], uploading: draft.state.uploading || 0 };
    workshopDrafts.set(key, {
      text: draft.state.text || '',
      bag,
      topic: draft.state.topic ? { ...draft.state.topic } : null,
      scope: draft.state.scope ? { ...draft.state.scope } : null,
      focus: draft.state.focus ? { ...draft.state.focus } : null,
      explicitContext,
      explicitSceneKey,
    });
  }
  function loadWorkshopDraft(key, scene) {
    const saved = key ? workshopDrafts.get(key) : null;
    if (key) workshopDrafts.delete(key);
    swappingWorkshopDraft = true;
    try {
      activeWorkshopKey = key;
      if (saved) {
        explicitContext = saved.explicitContext || null;
        explicitSceneKey = saved.explicitSceneKey || '';
        const canEnrich = Boolean(saved.focus?.domain !== 'workshop_quote' && !saved.explicitContext?.readKitSnapshot
          && scene?.scope?.area === 'workshop'
          && saved.scope?.area === 'workshop'
          && saved.scope?.object === scene.scope.object);
        const enriched = canEnrich ? contextFields(scene) : null;
        if (typeof draft.swapAttachmentBag === 'function') draft.swapAttachmentBag(saved.bag);
        draft.update({
          text: saved.text || '',
          ...(typeof draft.swapAttachmentBag === 'function' ? {} : {
            files: saved.bag?.files || [],
            notes: saved.bag?.notes || [],
            uploading: saved.bag?.uploading || 0,
          }),
          topic: (canEnrich && scene?.title) ? { area: cleanSpaceCopy(scene.area), title: cleanSpaceCopy(scene.title) } : (saved.topic || null),
          scope: enriched?.scope || saved.scope || null,
          focus: enriched?.focus || saved.focus || null,
        });
      } else {
        explicitContext = null;
        explicitSceneKey = '';
        if (typeof draft.swapAttachmentBag === 'function') draft.swapAttachmentBag({ files: [], notes: [], uploading: 0 });
        draft.update({
          text: '',
          ...(typeof draft.swapAttachmentBag === 'function' ? {} : { files: [], notes: [], uploading: 0 }),
          topic: null,
          scope: null,
          focus: null,
        });
        if (scene) useContext(scene);
      }
    } finally {
      swappingWorkshopDraft = false;
    }
  }
  function syncWorkshopScene(scene, { resetExplicit = false } = {}) {
    const nextKey = workshopSlotKey(scene);
    if (!activeWorkshopKey && !nextKey) return false;
    if (keepUnscoped && hasDraft()) return true;
    if (!nextKey) {
      if (!hasDraft()) {
        workshopDrafts.delete(activeWorkshopKey);
        activeWorkshopKey = '';
        dismissedWorkshopKey = '';
        return false;
      }
      return false;
    }
    if (hasDraft() && !activeWorkshopKey && draft.state.scope?.area !== 'workshop' && keepDraftScope(scene)) {
      return true;
    }
    if (activeWorkshopKey === nextKey) {
      if (dismissedWorkshopKey && nextKey === dismissedWorkshopKey) return true;
      if (hasDraft()) {
        if (draft.state.focus?.domain !== 'workshop_quote' && !explicitContext?.readKitSnapshot && draft.state.scope?.area === 'workshop' && draft.state.scope?.object === scene?.scope?.object) {
          useContext(scene);
        }
        return true;
      }
      if (draft.state.focus?.domain === 'workshop_quote' && explicitContext) return true;
      if (resetExplicit) resetContext(scene);
      else if (!explicitContext) useContext(scene);
      return true;
    }
    if (activeWorkshopKey === WORKSHOP_OVERVIEW_KEY
        && explicitContext?.scope?.area === 'workshop'
        && !workshopThread(explicitContext)
        && (isSummoned() || hasDraft())
        && scopeKeyOf(scene) === explicitSceneKey) {
      return true;
    }
    const prevInfo = workshopBareId(activeWorkshopKey);
    const nextInfo = workshopBareId(nextKey);
    if (prevInfo && nextInfo && !prevInfo.envId && nextInfo.envId && prevInfo.bare === nextInfo.bare) {
      activeWorkshopKey = nextKey;
      if (hasDraft() && !keepUnscoped && draft.state.scope?.area === 'workshop') useContext(scene);
      else if (!hasDraft()) useContext(scene);
      return true;
    }
    if (dismissedWorkshopKey && nextKey !== dismissedWorkshopKey) dismissedWorkshopKey = '';
    if (activeWorkshopKey) saveWorkshopDraft(activeWorkshopKey);
    loadWorkshopDraft(nextKey, scene);
    if (dismissedWorkshopKey && dismissedWorkshopKey === nextKey) resetContext(null);
    return true;
  }
  function takeContext() {
    const scene = getSceneContext();
    // 换日期或切换同名邮件、录音后，未发的那句仍属于原来的对象。
    if (keepUnscoped) return scene?.scope?.area === 'workshop'
      ? { focus: { app_label: '工坊', domain: 'workshop_detached' } } : {};
    if (draft.state.scope && keepDraftScope(scene) && !explicitContext?.readKitSnapshot) {
      return { scope: draft.state.scope, focus: draft.state.focus };
    }
    // 留在同一幕/同一对象上连续追问时保留本次显式话题，避免第 1 句与第 2 句 scope 错位断链；
    // 一旦底层页面切到别的对象/页面（或关闭气泡/切姿态），自动退回当前场景。
    if (explicitContext && scopeKeyOf(scene) !== explicitSceneKey) {
      explicitContext = null;
      explicitSceneKey = '';
    }
    const mounted = [...(streamBox.querySelectorAll?.('hk-inline-kit') || [])].map(e => e.widget?.getContext()).filter(Boolean);
    const ctx = explicitContext || (mounted.length === 1 && !scene?.scope?.object && scene?.focus?.kind !== 'desk_overview' ? mounted[0] : scene);
    const fields = contextFields(ctx);
    if (ctx?.readKitSnapshot) fields.kit_snapshot = ctx.readKitSnapshot();
    if (!fields.focus) {
      const sceneLabel = presenceLabel.replace(/^同[看听]\s*·\s*/, '');
      fields.focus = { app_label: `箱庭空间 · ${sceneLabel}`.slice(0, 40) };
    }
    return fields;
  }

  function resetContext(ctx) {
    explicitContext = null;
    explicitSceneKey = '';
    useContext(ctx);
  }
  function clearTopic() {
    const area = draft.state.scope?.area;
    const source = area === 'books' || isSong(draft.state);
    const emptySource = source && !hasDraft();
    if (hasDraft() && (source || ['mail', 'review', 'workshop'].includes(area))) keepUnscoped = true;
    if (activeWorkshopKey) {
      if (hasDraft()) {
        workshopDrafts.delete(activeWorkshopKey);
        activeWorkshopKey = '';
      } else {
        dismissedWorkshopKey = activeWorkshopKey;
      }
    }
    resetContext(null);
    if (emptySource) removedSceneKey = scopeKeyOf(getSceneContext());
  }


  const avatar = el('img', {
    class: 'sp-omni-avatar',
    src: '/static/icon.svg',
    alt: '箱庭',
  });

  const presencePill = el('span', { class: 'sp-omni-presence' }, presenceLabel);
  const topicChip = el('button', {
    type: 'button',
    class: 'sp-omni-topic-chip',
    hidden: true,
    title: '点击移除当前引用话题',
    onclick: clearTopic,
  });

  const { input, tray, fileInput, attachBtn, sendBtn, grow, bindDrop } = createDraftComposer(draft, {
    compact: true,
    onSend: () => submitMessage(),
    onStop: () => { void stopCurrent(); },
  });

  // 「整页」= 换形态入口；长回复在气泡里就地展开，不再用「全文↗」逼跳（2026-11-14 审计 #6 #8）
  const historyBtn = el('button', {
    type: 'button',
    class: 'sp-chip-btn sp-omni-hist-btn',
    title: '到整页对话',
    'aria-label': '整页对话',
    onclick: () => openPage(),
  }, spIcon('chat'), el('span', {}, '整页'));

  const streamBox = el('div', { class: 'sp-chat-stream' });
  // 气泡入口（用户 2026-11-12：「有时候想要长文本 有时候想要气泡 有时候就想要一整页的对话」「用入口来区分形态 不要强行融合」）：
  // 这一栏是随口说一句的地方。回复贴在输入栏上方，只留眼前这一来一回。
  // 长回复先就地展开；要翻历史或换形态，点栏上的「整页」。
  let bubbleExpanded = false;
  const moreBtn = el('button', {
    type: 'button',
    class: 'sp-chat-bubble-more',
    title: '在气泡里展开',
    onclick: () => {
      bubbleExpanded = !bubbleExpanded;
      renderStream();
    },
  }, '展开');
  const closeBtn = el('button', {
    type: 'button',
    class: 'sp-chat-bubble-x',
    title: '收起（Esc）',
    'aria-label': '收起这段对话',
    onclick: () => toggleHistory(false),
  }, spIcon('close'));
  // 接着哪一段（整页对话里的同一段）；点「新的一段」下一句就不接它（计划阶段 2.2）
  const threadLabel = el('span', { class: 'sp-chat-thread-label' });
  const freshBtn = el('button', { type: 'button', class: 'sp-chat-thread-fresh', onclick: () => startFresh() }, '新的一段');
  const earlierBtn = el('button', { type: 'button', class: 'sp-chat-thread-earlier', hidden: true, title: '看这段对话前面说的', onclick: () => revealEarlier() });
  const threadRow = el('div', { class: 'sp-chat-thread', hidden: true }, threadLabel, earlierBtn, freshBtn);
  function revealEarlier() {
    if (showEarlier) return;
    showEarlier = true;
    renderStream();
    streamBox.scrollTop = streamBox.scrollHeight;   // 先停在最后一句，再由他往上滚
  }
  function syncThreadRow() {
    threadRow.hidden = !chatThread || freshNext;
    threadLabel.textContent = chatTitle ? `接着「${chatTitle}」` : '接着刚才那段';
    draft.update({ chatThread: freshNext ? null : chatThread });
  }
  function startFresh() {
    if (explicitContext?.readKitSnapshot || deskItem(draft.state)) clearTopic();
    ++loadSeq;
    freshNext = true;
    showEarlier = false;
    turns = [];
    syncThreadRow();
    toggleHistory(false);
    syncIdleHint();
    input.focus();
    toast('下一句开新的一段');
  }
  const chatSheet = el('section', {
    class: 'sp-chat-bubble',
    hidden: true,
    'aria-label': '刚才的回复',
    'aria-live': 'polite',
  }, threadRow, streamBox);
  // 呼出后给一句空态引导；回答中改写「Esc 停止回答」，别整段藏起来让人发现不了停答
  const idleHint = el('p', { class: 'sp-omni-idle-hint', hidden: true, onclick: () => {
    if (sending || drawerOpen || !turns.length) return;
    toggleHistory(true);
    // 从整页接回的历史也可能仍在查办。只在本人重新展开这段记录时补读，不替收起的气泡清未读。
    if (!loadedAt || pendingFollowupFor === chatThread) void refreshBubble(chatThread);
  } }, '回车发送 · Esc 收起');
  // 手机上没有回车和 Esc 可按：只留「接着哪一段」，回答中什么都不写（停下按钮就在旁边）
  const touchOnly = () => { try { return matchMedia('(hover: none) and (pointer: coarse)').matches; } catch { return false; } };
  function syncIdleHint() {
    const keys = !touchOnly();
    if (sending) {
      idleHint.hidden = !keys;
      idleHint.textContent = 'Esc 停止回答';
    } else {
      const show = !drawerOpen;
      const where = chatThread && !freshNext ? (chatTitle ? `接着「${chatTitle}」` : '接着刚才那段') : '';
      idleHint.hidden = !show || (!keys && !where);
      if (!idleHint.hidden) {
        idleHint.textContent = [where, keys ? '回车发送 · Esc 收起' : ''].filter(Boolean).join(' · ');
        idleHint.classList?.toggle('is-openable', Boolean(where) && turns.length > 0);   // 点一下看刚才那一来一回
      }
    }
    if (isSummoned()) queueSync();
  }
  // 「整页」：先弄清气泡接着的是哪一段（若在途流式回复，静默交接不断后端生成），再去整页打开同一段
  async function detachForPage() {
    if (sending) {
      if (!Number.isInteger(chatThread) && startReadyPromise) {
        await Promise.race([startReadyPromise, new Promise((r) => setTimeout(r, 1500))]);
      }
      if (activeStreamAbort) {
        streamDetached = true;
        try { activeStreamAbort.abort(); } catch { /* ignore */ }
        activeStreamAbort = null;
      }
      clearInterval(waitTimer); waitTimer = null;
      sending = false;
      activeAssistantId = null;
      draft.update({ busy: false });
      loadedAt = 0;
    } else {
      await ensureHistoryLoaded();
    }
    return freshNext ? null : chatThread;
  }
  async function openPage() {
    const waiting = () => toast('附件还在上传，传好再打开整页');
    if (draft.state.uploading > 0) { waiting(); return; }
    toggleHistory(false);
    await detachForPage();
    if (onOpenPage?.() === false) waiting();
  }

  const secretBtn = el('button', {
    type: 'button',
    class: 'sp-talk-attach sp-talk-secret',
    title: '安全递交密码 / 密钥（明文不进对话，默认用完即焚）',
    'aria-label': '安全递交密码或密钥',
    onclick: () => {
      if (sending || draft.state.busy) return;
      openSecretModal({ onSubmit: (opts) => { void sendBubbleSecret(opts); } });
    },
  }, spIcon('lock'));

  const bar = el('div', { class: 'sp-omni-bar' },
    el('div', { class: 'sp-omni-left' }, avatar, presencePill, topicChip),
    attachBtn, secretBtn, input, fileInput,
    el('div', { class: 'sp-omni-right' }, historyBtn, sendBtn),
  );

  const sideHead = el('header', { class: 'sp-sidechat-head' },
    el('div', { class: 'sp-sidechat-head-l' },
      el('span', { class: 'sp-sidechat-dot', 'aria-hidden': 'true' }),
      el('span', { class: 'sp-sidechat-title' }, '小夏 · 并排陪伴'),
    ),
    el('div', { class: 'sp-sidechat-head-r' },
      el('button', {
        type: 'button',
        class: 'sp-sidechat-hbtn',
        title: '切到整页对话继续',
        onclick: () => { void openPage(); },
      }, '整页 ↗'),
    ),
  );

  const root = el('footer', { class: 'sp-omni-dock', role: 'region', 'aria-label': '箱庭对话栏' },
    sideHead,
    chatSheet,
    idleHint,
    tray, bar,
  );

  bindDrop(root);
  let prefill = ''; // 原样模板允许换一项重填；编辑、清空或交接后不再当作模板。
  let hadDraft = false;
  draft.subscribe(s => {
    const starting = !hadDraft && hasDraft();
    hadDraft = hasDraft();
    if (s.scope || !hadDraft) keepUnscoped = false;
    // 空稿时可自由切换；第一次输入或添加附件才绑定此时看到的对象，失败恢复沿用发送时的引用。
    if (starting && !keepUnscoped && !restoringDraft && !swappingWorkshopDraft && (!s.busy || removedSceneKey !== null)) {
      const scene = getSceneContext();
      if (removedHere(scene)) {
        keepUnscoped = true;
      } else if (!s.busy) {
        const sceneWsKey = workshopSlotKey(scene);
        if (dismissedWorkshopKey && sceneWsKey === dismissedWorkshopKey) {
          keepUnscoped = true;
          activeWorkshopKey = '';
          dismissedWorkshopKey = '';
        } else if (bindsObject(scene) && (!explicitContext || scopeKeyOf(scene) !== explicitSceneKey)) {
          if (sceneWsKey) activeWorkshopKey = sceneWsKey;
          resetContext(scene);
        } else if (sceneWsKey && !bindsObject(scene)) {
          activeWorkshopKey = sceneWsKey;
          resetContext(scene);
        }
      }
    }
    if (starting) removedSceneKey = null;
    if (s.text !== prefill) prefill = '';
    activeTopic = s.topic; syncTopicUi(); if (isSummoned()) queueSync();
  });

  function syncTopicUi() {
    if (!activeTopic) {
      topicChip.hidden = true;
      presencePill.hidden = false;
      return;
    }
    presencePill.hidden = true;
    topicChip.hidden = false;
    topicChip.replaceChildren(
      // 页面本身当话题时 area 和 title 是同一个名字（或 title 已带「area · 」前缀），只写一遍
      el('span', {}, !activeTopic.title || activeTopic.title === activeTopic.area
        ? (activeTopic.area || activeTopic.title || '关于')
        : (activeTopic.area && activeTopic.title.startsWith(`${activeTopic.area} · `)
          ? activeTopic.title
          : `${activeTopic.area || '关于'} · ${activeTopic.title}`)),
      spIcon('close'),
    );
  }

  let loadSeq = 0;   // 呼出时取「当前这一段」和点「看看」打开某一段可能前后脚：后发的那次说了算
  let followupTimer = null;
  let pendingFollowupFor = null;
  let followupTicks = 0;
  function scheduleBubbleFollowup(id, reset = false) {
    if (reset) followupTicks = 0;
    clearTimeout(followupTimer);
    if (!Number.isInteger(id) || followupTicks >= 36) return;
    followupTimer = setTimeout(() => {
      followupTicks += 1;
      void refreshBubble(id);
    }, 2500);
  }
  // 拉最新页会确认已读。说话栏还在不等于记录展开，后台提示也不能替本人读掉回报。
  async function refreshBubble(id) {
    if (disposed || sending || !drawerOpen || document.hidden || root.isConnected === false
        || !Number.isInteger(id) || chatThread !== id) return;
    clearTimeout(followupTimer);
    try {
      const more = await loadThread(id);
      if (disposed || !drawerOpen || chatThread !== id) return;
      renderStream();
      if (more) scheduleBubbleFollowup(id);
    } catch { /* 保留已有记录，稍后可重新展开 */ }
  }
  function appendLocalTurn(mine, awaitingAcceptance = false) {
    const reply = { role: 'nijika', text: awaitingAcceptance ? '正在发送…' : '正在想…',
      delivery: awaitingAcceptance ? 'sending' : null, pending: true, thinking: !awaitingAcceptance, prefetchSeq: loadSeq };
    turns.push(mine, reply);
    return reply;
  }
  async function loadThread(id, seq = ++loadSeq) {
    const full = await api(`/api/chat/threads/${id}?limit=40`);
    if (seq !== loadSeq || disposed || (full?.thread?.id != null && full.thread.id !== id)) return false;
    const msgs = full?.messages || [];
    const byId = new Map(msgs.map((m) => [m.id, m]));
    // 首开预取可能晚于回车，甚至晚于答完。发送不等历史；历史只能按 start 确认的父链补到这对消息前。
    const local = turns.at(-1);
    const prepend = local?.prefetchSeq === seq;
    if (prepend) {
      if (turns.length !== 2) return false;
      await startReadyPromise;
      if (disposed || seq !== loadSeq || chatThread !== id || turns.at(-1) !== local
          || !Number.isInteger(local.parentId) || !byId.has(local.parentId)) return false;
    }
    const path = [];
    const head = prepend ? byId.get(local.parentId) : msgs.at(-1);
    for (let m = head; m; m = m.parent_id != null ? byId.get(m.parent_id) : null) path.unshift(m);
    if (prepend) {
      turns.unshift(...path.slice(2 - WINDOW_TURNS).map(turnOf));
      if (drawerOpen) renderStream();
      return false;
    }
    const switched = chatThread !== id;
    if (switched && (explicitContext?.readKitSnapshot || (chatThread && deskItem(draft.state)))) clearTopic();
    chatThread = id;
    chatTitle = full?.thread?.title || '';
    syncThreadRow();
    if (!sending || switched) {
      turns = path.slice(-WINDOW_TURNS).map(turnOf);
      // 仍在生成不代表这个窗口仍连着。只保留同一答的断流态；终态、撤回、换段照常取新记录。
      const last = turns.at(-1);
      if (!switched && local?.detachedReply && last?.pending && last.id === local.id) turns[turns.length - 1] = local;
      pendingFollowupFor = full?.pending_followup ? id : null;
    }
    return Boolean(full?.pending_followup);
  }
  // 「当前这一段」：30 分钟内有动静的次对话接着聊；闲置后自动回到常驻主对话「虹夏」（main=1）
  let loadedAt = 0;
  async function ensureHistoryLoaded({ priming = false } = {}) {
    if (isFixtureMode() || freshNext || (priming && sending)) { syncIdleHint(); return; }
    if (loadedHistory && !Number.isInteger(pagePreferredThread) && Date.now() - loadedAt < 60_000) { syncIdleHint(); return; }
    loadedHistory = true;
    loadedAt = Date.now();
    const seq = ++loadSeq;
    try {
      const preferred = pagePreferredThread;
      pagePreferredThread = null;
      if (Number.isInteger(preferred)) {
        await loadThread(preferred, seq);
        syncIdleHint();
        return;
      }
      const cur = await api('/api/chat/current?main=1');
      if (seq !== loadSeq) return;
      const target = (cur?.thread && cur.fresh) ? cur.thread : (cur?.main_thread || null);
      if (!target) {
        if (turns.at(-1)?.prefetchSeq === seq) return;
        chatThread = null; chatTitle = '';
        if (!sending) turns = [];
        syncThreadRow(); syncIdleHint();
        return;
      }
      // current 不清未读，读取最新页会。预取慢回时用户可能已经收起或离开，下次呼出再取。
      if (priming) {
        const shell = shellOf();
        if (disposed || document.hidden || root.isConnected === false || (shell && !isSummoned(shell))) {
          loadedHistory = false;
          return;
        }
      }
      await loadThread(target.id, seq);
      syncIdleHint();
    } catch { loadedHistory = false; }
  }

  // 每条消息只建一次外层 .sp-turn 节点，流式增量与落定一律原地增量更新：
  // 绝不销毁重建节点、绝不重播 spTurnIn 入场动画；「已经 N 秒」仍由 syncWaitedSpan 就地改字。
  const lastCreation = (t, id) => turns.findLast(x => x.creations?.some(c => c.id === id)) === t;
  function turnNode(t) {
    const isLatestTurn = turns[turns.length - 1] === t;
    const openCards = (t.widgets || []).some((w) => w.state === 'open') || (t.secrets || []).some((s) => s.state === 'open');
    if (!t.node) {
      const bubbleEl = el('div', { class: 'sp-turn-bubble' });
      const secretHost = el('div', { class: 'sp-turn-secret-host', hidden: true });
      const dotEl = el('span', { class: 'sp-turn-dot', 'aria-hidden': 'true', hidden: true });
      const bodyEl = el('span', { class: 'sp-turn-body' });
      const waitedEl = el('span', { class: 'sp-turn-waited num', hidden: true });
      const textEl = el('div', { class: 'sp-turn-text' }, dotEl, bodyEl, waitedEl);
      const extrasEl = el('div', { class: 'sp-turn-extras', hidden: true });
      t.steerHost = el('div', { class: 'sp-turn-steers', hidden: true });
      bubbleEl.append(secretHost, t.steerHost, textEl, extrasEl);
      const node = el('div', { class: `sp-turn is-${t.role} is-entering` }, bubbleEl);
      const clearEntering = () => { node.classList?.remove?.('is-entering'); };
      node.addEventListener?.('animationend', (e) => {
        if (!e?.animationName || e.animationName === 'spTurnIn') clearEntering();
      }, { once: true });
      if (typeof setTimeout === 'function') {
        const tmr = setTimeout(clearEntering, 600);
        tmr?.unref?.();
      }
      t.node = node;
      t.bubbleEl = bubbleEl;
      t.secretHost = secretHost;
      t.textEl = textEl;
      t.dotEl = dotEl;
      t.bodyEl = bodyEl;
      t.waitedEl = waitedEl;
      t.extrasEl = extrasEl;
      t.textKey = '';
      t.secretKey = '';
      t.extrasKey = '';
    }
    const cls = t.node.classList;
    if (cls?.toggle) {
      cls.toggle('is-pending', Boolean(t.pending));
      cls.toggle('is-thinking', Boolean(t.thinking));
      cls.toggle('is-failed', t.tone === 'failed');
      cls.toggle('is-stopped', t.tone === 'stopped');
      cls.toggle('is-blocked', t.tone === 'blocked');
      cls.toggle('is-expanded', t.role === 'nijika' && bubbleExpanded);
    }

    // 密钥递交回执（仅用户消息）
    const ssList = t.role === 'user' ? (t.secretSent || []) : [];
    const secretKey = ssList.length ? JSON.stringify(ssList) : '';
    if (t.secretKey !== secretKey) {
      t.secretKey = secretKey;
      t.secretHost.hidden = !ssList.length;
      if (ssList.length) {
        t.secretHost.replaceChildren(...ssList.map((ss) => el('div', { class: 'sp-turn-secret-sent' },
          spIcon('lock', 'sp-turn-ico'),
          el('span', {}, `已安全递交「${ss.label}」`),
          el('small', {}, ss.from_vault ? '来自保险箱' : ss.saved_to_vault ? '已存保险箱' : '用完即焚'))));
      } else {
        t.secretHost.replaceChildren();
      }
    }

    const steers = t.steers || [];
    const steerKey = JSON.stringify(steers);
    if (t.steerKey !== steerKey) {
      t.steerKey = steerKey;
      t.steerHost.hidden = !steers.length;
      t.steerHost.replaceChildren(...steers.map(s => el('div', {},
        el('small', {}, s.missed ? '你补充 · 未确认这轮收到' : '你补充'), el('div', {}, s.text))));
    }

    // 正文槽位：流式阶段原地改纯文本（保留换行），落定后再换 Markdown 渲染；始终复用同一 .sp-turn
    const showText = Boolean(t.text || t.pending || t.thinking || !ssList.length);
    t.textEl.hidden = !showText;
    t.dotEl.hidden = !t.thinking;
    const isRich = t.role === 'nijika' && !t.pending && t.tone !== 'interrupted';
    const textMode = isRich ? 'md' : 'plain';
    const nextTextKey = `${textMode}|${t.text || ''}`;
    if (showText && t.textKey !== nextTextKey) {
      t.textKey = nextTextKey;
      t.bodyEl.classList?.toggle?.('is-streaming-text', Boolean(t.role === 'nijika' && t.pending));
      if (isRich) {
        t.plainTextNode = null;
        const rendered = renderChatBody(t.text);
        if (typeof rendered === 'string') {
          t.bodyEl.replaceChildren(document.createTextNode(rendered));
        } else {
          t.bodyEl.replaceChildren(rendered);
        }
      } else {
        if (!t.plainTextNode) {
          t.plainTextNode = document.createTextNode(t.text || '');
          t.bodyEl.replaceChildren(t.plainTextNode);
        } else {
          t.plainTextNode.textContent = t.text || '';
        }
      }
    }
    syncWaitedSpan(t);

    // 附加控件（图片缩略图、选项卡、密钥卡、拍板、建议、跳转链、重试、懂我/没懂）
    const extrasKey = `${(t.creations || []).filter(c => lastCreation(t, c.id)).map(c => c.id)}|${t.pending ? 'p' : 'd'}|${t.tone || ''}|${isLatestTurn ? 'l' : ''}|${JSON.stringify([t.receipt, t.workshopReceipt, t.cardFollowup])}|${JSON.stringify(t.images || [])}|${JSON.stringify(t.creations || [])}|${JSON.stringify(t.places || [])}|${JSON.stringify(t.placeMaps || [])}|${JSON.stringify(t.widgets || [])}|${JSON.stringify(t.secrets || [])}|${JSON.stringify(t.approvals || [])}|${JSON.stringify(t.suggestions || [])}|${t.mark ?? ''}|${openCards && sending ? 'b' : ''}`;
    if (t.extrasKey !== extrasKey) {
      t.extrasKey = extrasKey;
      const extraKids = [];
      if (t.cardFollowup) extraKids.push(el('div', { class: 'sp-turn-record' }, (t.tone === 'failed' ? '上次核对：' : '以上是当时的回复。上次核对：') + t.cardFollowup));
      if (t.receipt) extraKids.push(el('div', { class: 'sp-turn-record' }, t.receipt));
      if (!t.pending && t.workshopReceipt) {
        extraKids.push(el('div', { class: 'sp-turn-settled sp-turn-workshop' }, t.workshopReceipt));
      }
      if (!t.pending && (t.images || []).length) {
        extraKids.push(el('div', { class: 'sp-turn-images', style: 'display:flex;gap:8px;flex-wrap:wrap;margin:6px 0 4px' },
          ...(t.images || []).map((im) => el('a', {
            href: attachmentHref(`/api/chat/files/${encodeURIComponent(im.file_id)}`),
            target: '_blank',
            rel: 'noopener noreferrer',
            title: im.name || '查看大图',
            style: 'display:block;border-radius:10px;overflow:hidden;line-height:0;max-width:140px;max-height:110px',
          }, el('img', {
            src: attachmentHref(`/api/chat/files/${encodeURIComponent(im.file_id)}`),
            alt: im.name || '截图',
            loading: 'lazy',
            style: 'display:block;max-width:140px;max-height:110px;object-fit:cover;border-radius:10px',
          })))));
      }
      if (!t.pending) {
        for (const pm of t.placeMaps || []) {
          const surface = document.createElement('hk-place-map');
          surface.card = pm;
          extraKids.push(surface);
        }
        for (const w of t.widgets || []) extraKids.push(widgetNode(t, w));
        for (const s of t.secrets || []) extraKids.push(secretNode(t, s));
        for (const a of t.approvals || []) extraKids.push(approvalNode(t, a));
        if (isLatestTurn) {
          for (const sg of t.suggestions || []) {
            if ((sg.state || 'open') === 'open' && sg.items?.length) extraKids.push(suggestionsNode(sg));
          }
        }
      }
      if (!t.pending) {
        for (const {id} of t.creations || []) {
          if (!lastCreation(t, id)) continue;
          const surface = document.createElement('hk-inline-kit');
          surface.dataset.slug = id;
          surface.onAsk = askWithContext;
          extraKids.push(surface);
        }
      }
      const links = (t.creations || []).map((ui) => el('button', {
        type: 'button', class: 'sp-turn-link',
        onclick: () => window.dispatchEvent(new CustomEvent('hakoniwa:open-creation', { detail: { ...ui, userGesture: true } })),
      }, '打开作品 ↗'));
      if (!t.pending) {
        for (const pl of t.places || []) {
          links.push(el('button', {
            type: 'button', class: 'sp-turn-link sp-turn-place',
            onclick: () => window.dispatchEvent(new CustomEvent('hakoniwa:open-page', { detail: { ...pl, userGesture: true } })),
          }, pl.page === 'decide' ? `打开「${pl.label || '等你定'}」›` : `去「${pl.label}」看看 ›`));
        }
      }
      if (links.length) extraKids.push(el('div', { class: 'sp-turn-links' }, ...links));
      if (t.tone === 'interrupted' && !t.pending) {
        extraKids.push(el('span', { class: 'sp-turn-record' }, '回复未收全'));
        if (isLatestTurn) extraKids.push(el('button', {
          type: 'button', class: 'sp-chat-retry',
          onclick: () => { if (turns.at(-1) === t) void attachStreaming(t.id, t); },
        }, '继续接收'));
      }
      if (t.role === 'nijika' && !t.pending && t.tone === 'blocked') {
        extraKids.push(el('button', {
          type: 'button',
          class: 'sp-chat-retry',
          onclick: () => {
            let i = turns.indexOf(t);
            while (i >= 0 && turns[i].role !== 'user') i -= 1;
            const said = i >= 0 ? String(turns[i].text || '').trim() : '';
            if (said) submitMessage(said);
          },
        }, '再说一次'));
      }
      if (t.role === 'nijika' && !t.pending && t.id != null && t.mark !== undefined && (!t.tone || t.tone === 'ok')) {
        const chosen = MARK_WORDS.find(([v]) => v === t.mark);
        extraKids.push(el('div', { class: `sp-turn-marks${chosen ? ' is-chosen' : ''}`, role: 'group', 'aria-label': '这句话怎么样' },
          ...(chosen
            ? [el('button', { type: 'button', class: `sp-turn-mark is-on is-${chosen[0]}`, title: '点一下收回', onclick: () => { void setMark(t, ''); } }, chosen[1])]
            : MARK_WORDS.map(([v, word]) => el('button', { type: 'button', class: 'sp-turn-mark', onclick: () => { void setMark(t, v); } }, word)))));
      }
      t.extrasEl.hidden = extraKids.length === 0;
      t.extrasEl.replaceChildren(...extraKids);
    }
    return t.node;
  }

  // 先在界面上改，没存上就改回去
  async function setMark(t, verdict) {
    const before = t.mark ?? null;
    t.mark = verdict || null;
    renderStream();
    try {
      await api(`/api/chat/messages/${t.id}/mark`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ verdict }) });
      if (verdict === 'missed' || verdict === 'dont') toast('记下了。她回看的时候要给这句一个说法');
    } catch (e) {
      t.mark = before;
      renderStream();
      toast(`没记上：${e.message}`, 'error');
    }
  }

  function isT3ApprovalTarget(t3) {
    if (!t3 || typeof t3 !== 'object') return false;
    if (t3.is_approval) return true;
    if (Array.isArray(t3.allowed_decisions) && t3.allowed_decisions.length > 0) return true;
    const k = String(t3.kind || '').toLowerCase();
    return k.includes('approv') || k.includes('permission') || k === 'command' || k === 'file_change' || (k === 'plan' && Boolean(t3.has_actionable_plan));
  }

  function openT3Workshop(t3) {
    if (!t3 || typeof t3 !== 'object' || !t3.thread_id) return;
    window.dispatchEvent(new CustomEvent('hakoniwa:open-page', {
      detail: { page: 'workshop', thread_id: String(t3.thread_id), env_id: String(t3.env_id || ''), userGesture: true },
    }));
  }

  // 她给的选项卡：单选就地点；多选可勾选提交；多题问卷或弹窗模式居中弹出光学选择框
  function widgetNode(t, w) {
    if (w.state === 'answered' || w.state === 'accepted') return el('p', { class: 'sp-turn-settled' }, `已选：${w.chosen || '已回应'}`);
    if (w.state === 'submitting' || w.state === 'dispatching') return el('p', { class: 'sp-turn-settled' }, `正在提交给工坊…${w.prompt ? ` · ${w.prompt}` : ''}`);
    if (w.state === 'unknown') {
      const checkBtn = w.t3_target && t.id != null ? el('button', {
        type: 'button', class: 'sp-turn-link', disabled: Boolean(sending || w._reconciling),
        onclick: () => { void reconcileWidgetInBubble(t, w); },
      }, w._reconciling ? '核对中…' : '重新核对状态') : null;
      const goBtn = w.t3_target ? el('button', {
        type: 'button', class: 'sp-turn-link', onclick: () => openT3Workshop(w.t3_target),
      }, '去工坊确认 ›') : null;
      return el('p', { class: 'sp-turn-settled is-unknown', 'data-state': 'unknown', role: 'status' },
        el('span', {}, `${w.delivery_detail || '投递结果待核对（请勿重复提交）'}${w.prompt ? ` · ${w.prompt}` : ''}`),
        checkBtn, goBtn);
    }
    if (w.state !== 'open' && w.state !== 'failed') {
      const reopenBtn = w.discussed && w.reopenable !== false && w.t3_target && t.id != null ? el('button', {
        type: 'button', class: 'sp-turn-link', disabled: Boolean(sending || w._reopening),
        onclick: () => { void reopenWidgetInBubble(t, w); },
      }, w._reopening ? '展开中…' : '重新展开选择') : null;
      const goBtn = w.t3_target ? el('button', {
        type: 'button', class: 'sp-turn-link', onclick: () => openT3Workshop(w.t3_target),
      }, '去工坊 ›') : null;
      return el('p', { class: 'sp-turn-settled is-dismissed', 'data-state': 'dismissed' },
        el('span', {}, `${w.discussed ? '已转文字聊' : '已略过'}：${w.prompt}`),
        reopenBtn, goBtn);
    }
    const disabled = sending || t.id == null;
    const isT3Approval = isT3ApprovalTarget(w.t3_target);
    const canDiscussT3 = Boolean(w.t3_target && !isT3Approval);
    const startDiscuss = () => {
      void dismissWidgetInBubble(t, w, { discuss: true });
      input.focus();
    };
    if (w.mode === 'form' || w.presentation === 'modal') {
      const qCnt = w.questions?.length || 1;
      return el('div', { class: 'sp-turn-card', role: 'region', 'aria-label': w.prompt || '选择框' },
        el('div', { class: 'sp-turn-card-copy' },
          el('strong', {}, w.prompt || '请做选择', qCnt > 1 ? el('span', { class: 'sp-turn-card-badge' }, `${qCnt} 题`) : null),
          w.help_text ? el('small', {}, w.help_text) : null),
        el('div', { class: 'sp-turn-card-acts' },
          el('button', { type: 'button', class: 'sp-turn-opt is-primary', disabled, onclick: () => {
            openChoiceModal({
              card: w,
              onSubmit: (sub) => { void submitWidgetPayload(t, w, sub); },
              onDismiss: isT3Approval ? null : () => { void dismissWidgetInBubble(t, w, canDiscussT3 ? { discuss: true } : {}); },
              dismissLabel: canDiscussT3 ? '先聊聊' : '略过',
            });
          } }, '打开选择框'),
          canDiscussT3 ? el('button', { type: 'button', class: 'sp-turn-custom-btn', disabled, onclick: startDiscuss }, '先聊聊') : null));
    }
    const optionText = (o) => ordinaryChoice(w) && o.description ? o.label + ' · ' + o.description : o.label;
    if (w.mode === 'multi') {
      const minSel = w.required === false ? 0 : Math.max(1, w.min_select || 1);
      const selected = new Set();
      const submitBtn = el('button', {
        type: 'button', class: 'sp-turn-opt is-primary', disabled: disabled || minSel > 0,
        onclick: () => {
          const vals = [...selected];
          if (vals.length < minSel) return;
          const ordinary = ordinaryChoice(w);
          const text = visibleMultiChoice(w.options, vals, ordinary);
          const summary = ordinary ? boundedChoiceDisplay(text, 160, `共 ${vals.length} 项，详见回答`) : text;
          void submitWidgetPayload(t, w, { values: vals, summary: summary || '选填留空' });
        },
      }, minSel === 0 ? '留空提交' : `至少选 ${minSel} 项`);
      const optBtns = w.options.map((o) => {
        const b = el('button', {
          type: 'button', role: 'checkbox', 'aria-checked': 'false',
          class: `sp-turn-opt${o.style === 'primary' || o.recommended ? ' is-primary' : o.style === 'danger' ? ' is-danger' : ''}`,
          disabled,
          onclick: () => {
            if (selected.has(o.value)) selected.delete(o.value);
            else selected.add(o.value);
            const on = selected.has(o.value);
            b.classList.toggle('is-checked', on);
            b.setAttribute('aria-checked', String(on));
            const ok = selected.size >= minSel;
            submitBtn.disabled = disabled || !ok;
            submitBtn.textContent = selected.size > 0 ? `确认提交（${selected.size} 项）` : (minSel === 0 ? '留空提交' : `至少选 ${minSel} 项`);
          },
        }, optionText(o));
        return b;
      });
      return el('div', { class: 'sp-turn-widget', role: 'group', 'aria-label': w.prompt || '多选' },
        w.prompt ? el('p', { class: 'sp-turn-widget-prompt' }, w.prompt, el('span', { class: 'sp-turn-card-badge' }, '可多选')) : null,
        el('div', { class: 'sp-turn-opts' }, ...optBtns),
        el('div', { class: 'sp-turn-opts' },
          submitBtn,
          !isT3Approval ? el('button', {
            type: 'button', class: 'sp-turn-custom-btn', disabled,
            onclick: canDiscussT3 ? startDiscuss : () => { void dismissWidgetInBubble(t, w); },
          }, canDiscussT3 ? '先聊聊' : '略过') : null));
    }
    const optsRow = el('div', { class: 'sp-turn-opts' }, ...w.options.map((o) => el('button', {
      type: 'button',
      class: `sp-turn-opt${o.style === 'primary' || o.recommended ? ' is-primary' : o.style === 'danger' ? ' is-danger' : ''}`,
      disabled,
      onclick: () => { void pickOption(t, w, o); },
    }, optionText(o))));
    const box = el('div', { class: 'sp-turn-widget', role: 'group', 'aria-label': w.prompt || '选一个' },
      w.prompt ? el('p', { class: 'sp-turn-widget-prompt' }, w.prompt) : null,
      optsRow);
    if (w.allow_custom) {
      const custBtn = el('button', {
        type: 'button', class: 'sp-turn-custom-btn', disabled,
        onclick: () => {
          custBtn.hidden = true;
          const cin = el('input', { type: 'text', class: 'sp-turn-custom-in', maxlength: '240', placeholder: '写下你的想法，回车发出' });
          const sendCust = () => {
            const v = cin.value.trim();
            if (!v) return;
            void submitWidgetPayload(t, w, { value: v, label: v, summary: v });
          };
          cin.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); sendCust(); }
            else if (e.key === 'Escape') { e.stopPropagation(); custRow.remove(); custBtn.hidden = false; }
          });
          const custRow = el('div', { class: 'sp-turn-custom-row' },
            cin,
            el('button', { type: 'button', class: 'sp-turn-opt is-primary', onclick: sendCust }, '确定'));
          box.append(custRow);
          cin.focus();
        },
      }, '自己写一句…');
      optsRow.append(custBtn);
    }
    if (w.required === false) {
      optsRow.append(el('button', {
        type: 'button', class: 'sp-turn-custom-btn', disabled,
        onclick: () => { void submitWidgetPayload(t, w, { value: '', summary: '选填留空' }); },
      }, '留空提交'));
    }
    if (canDiscussT3) {
      optsRow.append(el('button', {
        type: 'button', class: 'sp-turn-custom-btn', disabled,
        onclick: startDiscuss,
      }, '先聊聊'));
    }
    return box;
  }

  function secretNode(t, s) {
    if (s.state === 'provided') {
      return el('p', { class: 'sp-turn-settled' }, `已安全递交：${s.label}（${s.saved_to_vault ? '已存保险箱' : '用完即焚'} · 明文未入对话）`);
    }
    if (s.state === 'skipped') {
      return el('p', { class: 'sp-turn-settled is-dismissed' }, `已跳过密钥填写：${s.label}`);
    }
    const disabled = sending || t.id == null;
    return el('div', { class: 'sp-turn-card is-secret', role: 'region', 'aria-label': `安全录入密钥：${s.label}` },
      el('div', { class: 'sp-turn-card-copy' },
        el('strong', {}, spIcon('lock', 'sp-turn-ico'), el('span', {}, s.label),
          el('span', { class: 'sp-turn-card-badge' }, s.in_vault ? '保险箱已有' : '用完即焚')),
        s.description ? el('small', {}, s.description) : null),
      el('div', { class: 'sp-turn-card-acts' },
        el('button', { type: 'button', class: 'sp-turn-custom-btn', disabled, onclick: () => { void skipSecretInBubble(t, s); } }, '跳过'),
        el('button', {
          type: 'button', class: 'sp-turn-opt is-primary', disabled,
          onclick: () => openSecretModal({
            requestCard: s,
            onSubmit: (opts) => { void submitSecretInBubble(t, s, opts); },
            onSkip: () => { void skipSecretInBubble(t, s); },
          }),
        }, '安全填写')));
  }

  function approvalNode(t, a) {
    if (a.state && a.state !== 'open' && a.state !== 'ask') {
      return el('p', { class: 'sp-turn-settled' }, `${decisionLabel(a.state)}：${a.title}${a.result ? `（${a.result}）` : ''}`);
    }
    return el('div', { class: `sp-turn-card is-approval${a.high_risk ? ' is-high-risk' : ''}`, role: 'region', 'aria-label': `待拍板：${a.title}` },
      el('div', { class: 'sp-turn-card-copy' },
        el('strong', {}, spIcon('shield', 'sp-turn-ico'), el('span', {}, a.title),
          a.kind ? el('span', { class: 'sp-turn-card-badge' }, a.kind) : null),
        a.did ? el('small', {}, a.did) : null),
      el('div', { class: 'sp-turn-card-acts' },
        el('button', {
          type: 'button', class: 'sp-turn-opt is-primary',
          onclick: () => openApprovalModal({
            itemId: a.id,
            preview: a,
            onDecided: (lbl, state) => {
              a.state = state;
              a.result = lbl;
              renderStream();
              if (onRunFinished) onRunFinished([]);
            },
          }),
        }, '查看并拍板')));
  }

  function suggestionsNode(sg) {
    return el('div', { class: 'sp-turn-sugs', role: 'group', 'aria-label': '备选下一步' },
      ...sg.items.map((item, idx) => el('div', { class: 'sp-turn-sug', style: `--stagger-i:${idx}` },
        el('button', {
          type: 'button', class: 'sp-turn-sug-main', disabled: sending,
          title: item.mode === 'fill' ? '填入输入框微调' : `直接发送：${item.text}`,
          onclick: () => {
            if (item.mode === 'fill') {
              input.value = item.text;
              grow();
              input.focus();
            } else {
              void submitMessage(item.text);
            }
          },
        }, item.label),
        el('button', {
          type: 'button', class: 'sp-turn-sug-edit', disabled: sending,
          'aria-label': `填入输入框微调：${item.label}`, title: '填入输入框微调',
          onclick: () => { input.value = item.text; grow(); input.focus(); },
        }, spIcon('pencil', 'sp-turn-ico')))));
  }

  function syncWaitedSpan(t) {
    if (!t?.pending) {
      if (t?.waitedEl) { t.waitedEl.hidden = true; t.waitedEl.textContent = ''; }
      return;
    }
    let waitedEl = t.waitedEl;
    if (!waitedEl || !waitedEl.isConnected) {
      const textEl = t.node?.querySelector?.('.sp-turn-text');
      if (!textEl) return;
      waitedEl = textEl.querySelector?.('.sp-turn-waited') || el('span', { class: 'sp-turn-waited num' });
      if (!waitedEl.isConnected) textEl.append(waitedEl);
      t.waitedEl = waitedEl;
    }
    const label = t.waited || '';
    if (waitedEl.textContent !== label) waitedEl.textContent = label;
    waitedEl.hidden = !label;
  }

  function paintWaited(t) {
    syncWaitedSpan(t);
  }

  // 眼前这一来一回从哪一句开始。她连着先开口了好几条（他上一句已经是很久以前的）时只摆最后两条，前面的往上看
  function tailStart() {
    let i = turns.length - 1;
    while (i > 0 && turns[i].role !== 'user') i -= 1;
    return turns.length - 1 - i > 2 ? turns.length - 2 : Math.max(0, i);
  }
  function renderStream() {
    // 平时只摆眼前这一来一回；往上滚或点「前面 N 句」，这里就是这段对话的小窗，能看前几轮
    const from = showEarlier ? 0 : tailStart();
    earlierBtn.hidden = showEarlier || from === 0;
    earlierBtn.textContent = `前面 ${from} 句`;
    const atBottom = streamBox.scrollHeight - streamBox.scrollTop - streamBox.clientHeight < 48;
    streamBox.classList?.toggle('is-window', showEarlier);
    syncChildren(streamBox, turns.filter((t,i) => i >= from || t.creations?.some(c => lastCreation(t,c.id))).map(turnNode));
    // 最后一条回复默认八行；装不下就地「展开 / 收起」，不跳整页。小窗里不截（本来就能滚）
    const replies = [...(streamBox.querySelectorAll?.('.sp-turn.is-nijika') || [])];
    const replyTurn = replies[replies.length - 1];
    for (const r of replies) {
      if (r !== replyTurn) {
        r.classList?.remove?.('is-last', 'is-expanded');
        r.querySelector?.('.sp-turn-bubble')?.classList?.remove?.('is-long');
      }
    }
    const reply = replyTurn?.querySelector?.('.sp-turn-bubble');
    const text = reply?.querySelector?.('.sp-turn-text');
    replyTurn?.classList?.toggle('is-expanded', bubbleExpanded);
    replyTurn?.classList?.add('is-last');
    const long = !showEarlier && Boolean(text) && (bubbleExpanded || text.scrollHeight > text.clientHeight + 4);
    reply?.classList?.toggle('is-long', long);
    moreBtn.textContent = bubbleExpanded ? '收起' : '展开';
    moreBtn.title = bubbleExpanded ? '收起长回复' : '在气泡里展开';
    if (reply?.append) {
      if (closeBtn.parentNode !== reply) reply.append(closeBtn);
      if (long) { if (moreBtn.parentNode !== reply) reply.append(moreBtn); }
      else if (moreBtn.parentNode) moreBtn.remove?.();
    }
    // 长原话也可上翻；正在回看或刚展开长回答时不抢滚动位置。
    if (atBottom && (showEarlier || !bubbleExpanded)) streamBox.scrollTop = streamBox.scrollHeight;
    queueSync();
  }
  // 在这一叠上往上滚：把前几轮接上来
  streamBox.addEventListener('wheel', (e) => {
    if (!showEarlier && streamBox.scrollTop <= 0 && e.deltaY < -4 && tailStart() > 0) revealEarlier();
  }, { passive: true });

  // 只维护壳的「气泡是否展开」状态和听歌页底部播控条抬升；不再扫描/隐藏舞台 DOM（避免整块页面元素消失、不可点与流式闪烁）
  let syncQueued = false;
  function shellOf() {
    return root.closest?.('.hk-space-root') || null;
  }
  function isSummoned(shell = shellOf()) {
    return Boolean(drawerOpen || shell?.classList?.contains?.('is-chat-summoned'));
  }
  function queueSync() {
    if (syncQueued || typeof requestAnimationFrame !== 'function') return;
    syncQueued = true;
    requestAnimationFrame(() => { syncQueued = false; syncShell(); });
  }
  function syncShell() {
    const shell = shellOf();
    if (!shell) return;
    const active = isSummoned(shell);
    shell.classList?.toggle?.('is-bubble-open', drawerOpen);
    const stage = shell.querySelector?.('.sp-stage-main');
    // 听歌页按当前唱机舱/播放条实测高度抬起说话栏，避免盖住底部播控键
    if (active && stage && shell.dataset?.posture === 'music' && root.style?.setProperty) {
      const musicBar = stage.querySelector?.('.sp-vinyl-pod');
      const sr = shell.getBoundingClientRect?.();
      const mr = musicBar?.getBoundingClientRect?.();
      if (sr && mr && mr.width > 0 && mr.height > 0) {
        const lift = Math.max(0, Math.ceil(sr.bottom - mr.top + 8));
        root.style.setProperty('--sp-dock-lift', `${lift}px`);
      } else {
        root.style.removeProperty('--sp-dock-lift');
      }
    } else {
      root.style?.removeProperty?.('--sp-dock-lift');
    }
  }
  let disposed = false;
  const onWinResize = () => { if (!disposed && isSummoned()) queueSync(); };
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('resize', onWinResize);
  }

  async function toggleHistory(open) {
    drawerOpen = Boolean(open) && turns.length > 0;
    chatSheet.hidden = !drawerOpen;
    if (!drawerOpen) {
      clearTimeout(followupTimer);
      bubbleExpanded = false;
      showEarlier = false;
      if (!sending) {
        explicitContext = null;
        explicitSceneKey = '';
      }
    }
    syncIdleHint();
    if (drawerOpen) renderStream();
    else syncShell();
  }
  // 点到气泡外的空白处收起抽屉；点在页面交互控件（按钮、链接、输入、轨道、图表点等）上，或在桌面端右侧分屏并排停靠态时不收起
  const onDocPointerDown = (e) => {
    if (disposed || e.target?.closest?.('dialog.sp-chat-modal')) return;
    const sh = shellOf();
    const dockedSide = sh && typeof matchMedia === 'function' && matchMedia('(min-width: 1024px)').matches
      && !['desk', 'talk', 'workshop'].includes(sh.dataset?.posture || '');
    if (dockedSide) return;
    if (drawerOpen && !sending && root.isConnected && !root.contains(e.target)) {
      if (e.target?.closest?.('button, a, input, textarea, select, [role="button"], [role="tab"]')) return;
      toggleHistory(false);
    }
  };
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('pointerdown', onDocPointerDown);
  }

  async function submitMessage(overrideText = '') {
    if (sending || draft.state.busy) return;
    if (draft.state.uploading) { toast('图片还在识别，稍等一下'); return; }
    const raw = (overrideText || input.value).trim();
    if (!raw && !draft.state.files.length) {
      input.focus();
      return;
    }

    draft.update({ text: raw });
    const context = takeContext();
    const wasUnscoped = keepUnscoped;
    const sendWorkshopKey = wasUnscoped ? '' : (workshopSlotKey(context) || (context?.scope ? '' : activeWorkshopKey));
    const snap = draft.take();
    const files = snap.files;
    draft.update({ busy: true });

    // 加载历史也是异步操作，先锁住发送，避免快速连按提交两次。
    // 若气泡抽屉此刻正展开在某段对话上（用户看着这段在回话），直接回进眼前这段，不暗中切走。
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    let cancelled = false;
    let mine, pendingTurn;
    const restoreDraft = () => {
      // 补写会与未送达的原稿、附件合并，不等于同意把它们改发给当前页面的对象。
      if (sendWorkshopKey && activeWorkshopKey !== sendWorkshopKey) {
        const prev = workshopDrafts.get(sendWorkshopKey);
        const mergedFiles = [...snap.files, ...(prev?.bag?.files || [])];
        const nextUnscoped = Boolean(wasUnscoped);
        workshopDrafts.set(sendWorkshopKey, {
          text: [snap.text, prev?.text].filter(Boolean).join('\n'),
          bag: {
            files: mergedFiles,
            notes: [...(prev?.bag?.notes || [])],
            uploading: prev?.bag?.uploading || 0,
          },
          topic: nextUnscoped ? null : (prev?.topic || snap.topic || null),
          scope: nextUnscoped ? null : (prev?.scope || context.scope || null),
          focus: nextUnscoped ? null : (prev?.focus || context.focus || null),
          explicitContext: nextUnscoped ? null : (prev?.explicitContext || null),
          explicitSceneKey: nextUnscoped ? '' : (prev?.explicitSceneKey || ''),
        });
        return;
      }
      if (!sendWorkshopKey && activeWorkshopKey && hasDraft()) {
        saveWorkshopDraft(activeWorkshopKey);
        loadWorkshopDraft('', null);
      }
      const unscoped = wasUnscoped || keepUnscoped;
      restoringDraft = true;
      try {
        if (unscoped) keepUnscoped = true;
        draft.restore({ ...snap, topic: null });
        if (unscoped) {
          resetContext(null);
          keepUnscoped = true;
          if (activeWorkshopKey) activeWorkshopKey = '';
        } else if (bindsObject(context)) {
          if (sendWorkshopKey) activeWorkshopKey = sendWorkshopKey;
          draft.update({ ...context, topic: snap.topic });
        }
      } finally {
        restoringDraft = false;
      }
    };
    cancelUnsent = () => {
      cancelUnsent = null;
      cancelled = true;
      if (mine) turns = turns.filter(t => t !== mine && t !== pendingTurn);
      const ctx = explicitContext, sceneKey = explicitSceneKey;
      markTurnStopped(null);  // 还没送到，不能把旧对话标成停下
      if (!sendWorkshopKey || activeWorkshopKey === sendWorkshopKey) {
        explicitContext = ctx;
        explicitSceneKey = sceneKey;
      }
      restoreDraft();
    };
    if (workshopThread(context) && !isFixtureMode()) {
      // 先锁定这次发送的快照。异步核对期间用户仍可切换线程，失败按原对象恢复。
      const target = workshopBareId(sendWorkshopKey);
      try {
        if (!target?.envId || !target.bare) throw new Error('unknown target');
        const path = '/api/t3/threads/' + encodeURIComponent(target.bare);
        const { meta } = await api(path + '?include_diff=0&max_messages=1&env=' + encodeURIComponent(target.envId));
        if (meta?.environment_id !== target.envId || meta.thread_id !== target.bare || meta.archived) {
          throw new Error('target changed');
        }
      } catch {
        if (!cancelled) {
          cancelUnsent?.();
          toast('没能确认原会话，草稿已保留。重新连接或取消引用后再发。', 'error');
        }
        return;
      }
      if (cancelled) return;
    }
    if (!(drawerOpen && chatThread && !freshNext)) {
      await ensureHistoryLoaded();   // 先知道接着哪一轮聊，再把这句放上去
    }
    if (cancelled) return;
    for (const sg of turns[turns.length - 1]?.suggestions || []) sg.state = 'dismissed';
    mine = { role: 'user', text: [raw, ...files.map(f => `〔附件：${f.name}〕`)].filter(Boolean).join('\n') };
    pendingTurn = appendLocalTurn(mine, true);
    await toggleHistory(true);
    if (cancelled) return;
    cancelUnsent = null;

    if (isFixtureMode()) {
      fixtureTimer = setTimeout(() => {
        fixtureTimer = null;
        stopHook = null;
        if (abortSend) { abortSend = false; return; }
        pendingTurn.text = `收到啦！关于「${raw.slice(0, 24)}」，我已经记下了，日历上也排好了~`;
        // 和真接口一样：她答话里点到的地方，服务端会带一条 mention（agent_ui.page_mentions）
        pendingTurn.places = placesOf([{ type: 'mention', page: 'calendar', label: '日历' }]);
        pendingTurn.pending = false;
        pendingTurn.thinking = false;
        sending = false;
        draft.update({ busy: false });
        renderStream();
        syncIdleHint();
        input.focus();
      }, 240);
      stopHook = async () => {
        if (fixtureTimer) {
          clearTimeout(fixtureTimer);
          fixtureTimer = null;
        }
        stopHook = null;
        abortSend = false;
        pendingTurn.text = '（这一轮停下了）';
        pendingTurn.pending = false;
        pendingTurn.thinking = false;
        pendingTurn.tone = 'stopped';
        sending = false;
        draft.update({ busy: false });
        if (drawerOpen) toggleHistory(false);
        renderStream();
        syncIdleHint();
        input.focus();
      };
      return;
    }

    // 告诉她你正看着哪一幕、点的是哪张卡（服务端只认 app_label / title / subtitle 这几个字段），存在这句话上
    const body = {
      text: raw,
      file_ids: files.map((f) => f.id),
      ...context,
      ...(sessionStorage.getItem('hk.music.session') ? { music_session: sessionStorage.getItem('hk.music.session') } : {}),
      ...(sessionStorage.getItem('hk.space.session') ? {
        space_session: sessionStorage.getItem('hk.space.session'),
        space_surface: sessionStorage.getItem('hk.space.surface') || '',
      } : {}),
      ...(freshNext || !chatThread ? { fresh: freshNext } : { thread_id: chatThread }),
    };
    await follow('/api/chat/bubble', body, pendingTurn, restoreDraft);
    // 一次选区只随这句送出。下一句仍可继续问相同会话。
    if (context.focus?.domain === 'workshop_quote' && sendWorkshopKey === activeWorkshopKey && !hasDraft()) {
      resetContext(getSceneContext());
    }
  }

  // 点了她给的一个选项：这一下就是你的回答，她接着往下说（和整页对话里点那张卡是同一个接口）
  async function pickOption(t, w, o) {
    await submitWidgetPayload(t, w, { value: o.value, label: o.label, summary: visibleMultiChoice([o], [o.value], ordinaryChoice(w)) });
  }

  async function submitWidgetPayload(t, w, sub) {
    if (sending || draft.state.busy || t.id == null || w.state !== 'open') return;
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    draft.update({ busy: true });
    const before = { state: w.state, chosen: w.chosen };
    const isT3 = Boolean(w.t3_target);
    const summary = sub.summary || sub.label || sub.value || (sub.values || []).join('、') || '已提交';
    Object.assign(w, isT3 ? { state: 'submitting', chosen: '' } : { state: 'answered', chosen: summary });
    for (const sg of t.suggestions || []) sg.state = 'dismissed';
    const mine = { role: 'user', text: summary };
    const pendingTurn = appendLocalTurn(mine);
    renderStream();
    const payload = {
      widget_id: w.id,
      ...('value' in sub ? { value: sub.value } : {}),
      ...('values' in sub ? { values: sub.values } : {}),
      ...('answers' in sub ? { answers: sub.answers } : {}),
      ...(sub.custom ? { custom: sub.custom } : {}),
      ...(sub.label ? { label: sub.label } : {}),
    };
    let notSent = false;
    await follow(`/api/chat/messages/${t.id}/widget`, payload, pendingTurn, (e) => {
      notSent = true;
      const why = e?.data?.error;
      const canRetry = why === 't3_reply_failed' || (why === 'invalid' && e.status === 400) || why === 'busy';
      if (!isT3 || canRetry) {
        Object.assign(w, why === 'dismissed' ? { state: 'dismissed', chosen: '' } : before);
      } else {
        Object.assign(w, { state: why === 'uncertain_delivery' ? 'unknown' : 'dismissed', chosen: '' });
        pendingTurn.text = cleanSpaceCopy(e?.data?.detail || '') || '暂时无法确认回答是否送达，请刷新对话或到工坊核验。';
        loadedAt = 0;
      }
      if (why === 'already_answered') {
        loadedAt = 0;
        loadedHistory = false;
        void ensureHistoryLoaded().then(() => renderStream());
      }
      turns = turns.filter((x) => x !== mine);
      renderStream();
      return isT3 && !canRetry;
    });
    if (!notSent && isT3 && w.state === 'submitting' && (pendingTurn.id != null || pendingTurn.tone === 'ok' || pendingTurn.tone === 'stopped')) {
      Object.assign(w, { state: 'answered', chosen: summary });
      renderStream();
    }
  }

  async function dismissWidgetInBubble(t, w, opts = {}) {
    if (t.id == null || w.state !== 'open') return;
    const discuss = Boolean(opts.discuss);
    const beforeState = w.state;
    const beforeDiscussed = w.discussed;
    w.state = 'dismissed';
    if (discuss) w.discussed = true;
    renderStream();
    try {
      await api(`/api/chat/messages/${t.id}/widget`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ widget_id: w.id, dismiss: true, ...(discuss ? { discuss: true } : {}) }),
      });
    } catch (e) {
      w.state = beforeState;
      w.discussed = beforeDiscussed;
      renderStream();
      toast(e?.message || '没能略过', 'error');
    }
  }

  async function reopenWidgetInBubble(t, w) {
    if (sending || t.id == null || w._reopening) return;
    w._reopening = true;
    renderStream();
    try {
      await api(`/api/chat/messages/${t.id}/widget`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ widget_id: w.id, reopen: true }),
      });
      w.state = 'open';
      delete w.discussed;
      delete w.reopenable;
    } catch (e) {
      const msg = String(e?.message || '这条提问已更新，请到工坊查看');
      if (msg.includes('已处理') || msg.includes('新问题') || msg.includes('409') || msg.includes('dismissed')) {
        w.reopenable = false;
      }
      toast(msg, 'error');
      loadedAt = 0;
      if (!sending && Number.isInteger(chatThread)) void loadThread(chatThread).then(() => renderStream()).catch(() => {});
    } finally {
      delete w._reopening;
      renderStream();
    }
  }

  async function reconcileWidgetInBubble(t, w) {
    if (sending || t.id == null || w._reconciling) return;
    w._reconciling = true;
    renderStream();
    try {
      const res = await api(`/api/chat/messages/${t.id}/widget`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ widget_id: w.id, reconcile: true }),
      });
      if (res?.state === 'open') {
        w.state = 'open';
        delete w.delivery_detail;
      } else if (res?.state === 'answered' || res?.state === 'accepted') {
        w.state = 'answered';
        if (res.chosen) w.chosen = res.chosen;
      } else if (res?.detail) {
        w.delivery_detail = res.detail;
      }
      if (res?.detail) toast(res.detail, res.ok ? 'info' : 'error');
      loadedAt = 0;
      if (!sending && Number.isInteger(chatThread)) void loadThread(chatThread).then(() => renderStream()).catch(() => {});
    } catch (e) {
      toast(`核对失败：${e?.message || '请稍后再试'}`, 'error');
    } finally {
      delete w._reconciling;
      renderStream();
    }
  }

  async function submitSecretInBubble(t, s, opts) {
    if (sending || draft.state.busy || t.id == null || s.state !== 'open') return;
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    draft.update({ busy: true });
    const before = { state: s.state, saved_to_vault: s.saved_to_vault };
    const savedFlag = Boolean(opts.saveToVault || opts.useVault);
    Object.assign(s, { state: 'provided', saved_to_vault: savedFlag });
    const mine = {
      role: 'user',
      text: (opts.note || '').trim(),
      secretSent: [{ type: 'secret_sent', label: s.label || s.name, name: s.name, saved_to_vault: savedFlag, from_vault: Boolean(opts.useVault) }],
    };
    const pendingTurn = appendLocalTurn(mine);
    await toggleHistory(true);
    await follow(`/api/chat/messages/${t.id}/secret`, {
      secret_id: s.id,
      ...(opts.useVault ? { use_vault: true } : { value: opts.value }),
      save_to_vault: Boolean(opts.saveToVault),
      ...(opts.note ? { note: opts.note } : {}),
    }, pendingTurn, () => {
      Object.assign(s, before);
      turns = turns.filter((x) => x !== mine);
      renderStream();
    });
  }

  async function skipSecretInBubble(t, s) {
    if (t.id == null || s.state !== 'open') return;
    const before = s.state;
    s.state = 'skipped';
    renderStream();
    try {
      await api(`/api/chat/messages/${t.id}/secret`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ secret_id: s.id, skip: true }),
      });
    } catch (e) {
      s.state = before;
      renderStream();
      toast(e?.message || '没能跳过', 'error');
    }
  }

  async function sendBubbleSecret(opts) {
    if (sending || draft.state.busy) return;
    const context = takeContext();
    useContext(null);
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    draft.update({ busy: true });
    if (!(drawerOpen && chatThread && !freshNext)) await ensureHistoryLoaded();
    if (abortSend) { abortSend = false; sending = false; draft.update({ busy: false }); return; }
    const savedFlag = Boolean(opts.saveToVault || opts.useVault);
    const labelText = (opts.label || opts.secretName || '临时密钥').trim();
    const mine = {
      role: 'user',
      text: (opts.note || '').trim(),
      secretSent: [{ type: 'secret_sent', label: labelText, name: opts.secretName || 'SECRET', saved_to_vault: savedFlag, from_vault: Boolean(opts.useVault) }],
    };
    const pendingTurn = appendLocalTurn(mine);
    await toggleHistory(true);
    await follow('/api/chat/bubble/secret', {
      label: labelText,
      ...(opts.secretName ? { secret_name: opts.secretName } : {}),
      ...(opts.useVault ? { use_vault: true } : { value: opts.value }),
      save_to_vault: Boolean(opts.saveToVault),
      ...(opts.note ? { note: opts.note } : {}),
      ...context,
      ...(freshNext || !chatThread ? { fresh: freshNext } : { thread_id: chatThread }),
    }, pendingTurn, () => {
      turns = turns.filter((x) => x !== mine);
      renderStream();
    });
  }

  // 一句发出去或切回在途回复时盯着她这一轮：边出边原地更新，答完落定；切去整页时静默交接不断后端生成
  async function consumeStream(pendingTurn, connect, { isAttach = false, body = null, onNotSent = null } = {}) {
    let submitted = isAttach, final = null;
    const ordinaryPost = !isAttach && pendingTurn.delivery === 'sending';
    let resolveStartReady, cancelled = false;
    // Esc 允许立刻输入下一句；旧请求随后至多能按自己的首个有效编号补发一次停止。
    let replyId = isAttach ? activeAssistantId : null;
    cancelPendingPost = () => {
      cancelled = true;
      clearInterval(waitTimer); waitTimer = null;
      pendingTurn.waited = '';
      resolveStartReady?.();
    };
    let attachAid = null;
    const ctl = typeof AbortController === 'function' ? new AbortController() : null;
    activeStreamAbort = ctl;
    streamDetached = false;
    startReadyPromise = new Promise((resolve) => { resolveStartReady = resolve; });
    if (isAttach) resolveStartReady?.();
    const isDetached = () => cancelled || streamDetached || Boolean(ctl?.signal?.aborted);
    try {
      const startedAt = Date.now();
      clearInterval(waitTimer);
      waitTimer = setInterval(() => {
        const next = waitedWords(Date.now() - startedAt);
        if (next === (pendingTurn.waited || '')) return;
        pendingTurn.waited = next;
        paintWaited(pendingTurn);
      }, 1000);
      // 服务端先落答，再起标题。收到终帧就显示、释放输入；尾流只补同段标题，断了也不撤回答复。
      let finish;
      const answered = new Promise(resolve => { finish = resolve; });
      const stream = connect((name, data, meta) => {
        if (disposed || ctl?.signal?.aborted || (final && name !== 'title')) return;
        if (name === 'start') {
          const id = data?.assistant?.id;
          if (replyId != null || !Number.isSafeInteger(id) || id <= 0) return;
          replyId = id;
          if (cancelled) {
            api(`/api/chat/messages/${id}/stop`, { method: 'POST', body: '{}' })
              .then((res) => { if (!disposed) toastStopOutcome(res); })
              .catch(() => {
                if (!disposed) toast('上一句没能确认停止，请核对原对话', 'error');
              });
            return;
          }
        }
        if (isDetached()) return;
        const seq = Number(meta?.id);
        if (Number.isSafeInteger(seq) && seq > 0) pendingTurn.after = seq;
        if (name === 'start') {
          submitted = true;
          pendingTurn.parentId = data?.user?.parent_id;
          activeAssistantId = replyId;
          if (pendingTurn.delivery === 'sending') {
            pendingTurn.delivery = 'accepted';
            pendingTurn.text = '已送达，等回复…';
            renderStream();
          }
          const tid = data?.thread?.id ?? chatThread;
          chatTitle = data?.thread?.title || (tid === chatThread ? chatTitle : '');
          chatThread = tid;
          freshNext = false;
          loadedHistory = true; loadedAt = Date.now();
          syncThreadRow();
          resolveStartReady?.();
        } else if (name === 'nijika') {
          pendingTurn.delivery = null;
          if (Array.isArray(data?.steers)) pendingTurn.steers = data.steers
            .filter(text => typeof text === 'string' && text.trim()).map(text => ({ text }));
          pendingTurn.thinking = !data?.text;
          pendingTurn.text = cleanTalk(data?.text || [data?.said, data?.status].filter(Boolean).join('\n') || '正在想…');
          pendingTurn.creations = creationsOf(data?.ops || []);
          pendingTurn.receipt = receiptOf(data?.ops || []);
          renderStream();
        } else if (name === 'title' && data?.title && !freshNext && data.thread_id === chatThread) {
          chatTitle = data.title;
          syncThreadRow();
        } else if (name === 'done' || name === 'error') {
          final = data?.message || null;
          if (final) finish();
          if (name === 'done' && data?.pending_followup && Number.isInteger(chatThread)) {
            loadedAt = 0;
            scheduleBubbleFollowup(chatThread, true);
          }
        }
      }, ctl?.signal);
      await Promise.race([answered, stream]);
      if (isDetached() || disposed) return;
      if (!final) throw new Error('这一轮的结果没收到，到整页对话里看看');
      pendingTurn.id = final.id ?? pendingTurn.id ?? null;
      pendingTurn.steers = steersOf(final.parts);
      pendingTurn.images = imagesOf(final.parts);
      pendingTurn.receipt = receiptOf(final.parts);
      pendingTurn.cardFollowup = final.card_followup;
      pendingTurn.workshopReceipt = workshopReceiptOf(final.parts);
      pendingTurn.creations = creationsOf(final.parts);
      pendingTurn.places = placesOf(final.parts);
      pendingTurn.placeMaps = placeMapsOf(final.parts);
      pendingTurn.widgets = widgetsOf(final.parts);
      pendingTurn.secrets = secretsOf(final.parts);
      pendingTurn.suggestions = suggestionsOf(final.parts);
      pendingTurn.approvals = approvalsOf(final.parts);
      pendingTurn.mark = final.status === 'done' ? (final.mark || null) : undefined;
      if (final.status === 'failed') {
        pendingTurn.text = cleanTalk(final.error || '这一轮没跑通，再说一次就行');
        pendingTurn.tone = 'failed';
      } else {
        pendingTurn.text = cleanTalk(partsText(final.parts, { omitImages: pendingTurn.images.length > 0 }) || (final.status === 'stopped' ? '（这一轮停下了）' : ''));
        pendingTurn.tone = final.status === 'stopped' ? 'stopped' : 'ok';
      }
      pendingTurn.pending = false;
      pendingTurn.thinking = false;
      renderStream();
      if (onRunFinished) onRunFinished(final.parts || []);
    } catch (e) {
      if (isDetached() || disposed || final || (!ordinaryPost && !submitted && e?.name === 'AbortError')) return;
      // 已确认受理的 POST 断流：只续接原答一次。续接仍断，保留片段，交给本人按需再读。
      const accepted = submitted && replyId != null;
      if (accepted && !isAttach) attachAid = replyId;
      const busy = !submitted && e?.status === 409;
      const steerAid = busy ? Number(e?.data?.assistant_id) : NaN;
      const steerText = typeof body?.text === 'string' ? body.text.trim() : '';
      // 旧轮插话只接收纯文本，不能把点名的另一件事丢给它。
      const itemBusy = busy && (deskItem(body) || body?.scope?.area === 'workshop' || body?.focus?.domain === 'workshop_detached');
      if (busy && !itemBusy && Number.isSafeInteger(steerAid) && steerAid > 0 && steerText) {
        try {
          await api(`/api/chat/messages/${steerAid}/steer`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text: steerText }),
          });
          if (isDetached() || disposed) return;
          loadedAt = 0;
          pendingTurn.delivery = null;
          pendingTurn.id = steerAid;
          pendingTurn.text = '正在结合你的补充继续想…';
          pendingTurn.pending = true;
          pendingTurn.thinking = true;
          pendingTurn.tone = '';
          renderStream();
          toast('已把这句补进当前回复');
          attachAid = steerAid;
        } catch { /* 插话失败再退回下面的忙碌提示 */ }
      }
      if (isDetached() || disposed) return;
      if (accepted && isAttach) {
        pendingTurn.detachedReply = true;
        const unavailable = [401, 403, 404, 410].includes(e?.status);
        if (unavailable) {
          Object.assign(pendingTurn, turnOf({ id: replyId, status: 'failed', parts: [], error: '这条回复暂时无法查看。' }));
        } else {
          pendingTurn.id = replyId;
          if ((pendingTurn.thinking && pendingTurn.text === '正在想…') || pendingTurn.delivery === 'accepted') pendingTurn.text = '';
          pendingTurn.pending = pendingTurn.thinking = false;
          pendingTurn.tone = 'interrupted';
        }
        loadedAt = 0;
      } else if (!attachAid) {
        // 没收到首帧不等于没送到。已有编号只续接原答；没有编号不按正文或最近一段猜。
        const rejected = [400, 401, 403, 404, 405, 409, 410, 413, 415, 422].includes(e?.status);
        const uncertain = ordinaryPost && !submitted && !rejected;
        const original = Number.isSafeInteger(body?.thread_id) && body.thread_id > 0;
        const unknown = original ? '暂时无法确认是否送达，请先核对原对话，不要重复发送。'
          : '暂时无法确认是否送达，草稿已保留，请先不要重复发送。';
        pendingTurn.text = itemBusy ? '上一轮还在回复，这件事还没发。等回复结束后再发。'
          : busy ? cleanSpaceCopy(e?.data?.detail || '') || '上一轮还在回复，稍等片刻或去整页对话补充一句。'
          : uncertain ? unknown
          : submitted ? `这轮回复暂时没取到（${cleanSpaceCopy(e.message || '请稍后再试')}），到整页对话里能看到。`
            : `这句没送到（${cleanSpaceCopy(e.message || '请稍后再试')}）。再发一次就行。`;
        pendingTurn.pending = false;
        pendingTurn.thinking = false;
        pendingTurn.tone = 'failed';
        renderStream();
        if (busy) loadedAt = 0;
        const handled = !submitted && onNotSent?.(e);
        if (!busy && !handled) toast(uncertain ? unknown : '发送未完成，请稍后重试', 'error');
      }
    } finally {
      resolveStartReady?.();
      if (activeStreamAbort === ctl) {
        cancelPendingPost = null;
        activeStreamAbort = null;
        clearInterval(waitTimer); waitTimer = null;
        pendingTurn.waited = '';
        if (!isDetached()) {
          sending = false;
          activeAssistantId = null;
          if (!attachAid) {
            draft.update({ busy: false });
            renderStream();
            syncIdleHint();
            if (isSummoned()) input.focus();
          }
        }
      }
    }
    if (attachAid && !isDetached()) {
      return attachStreaming(attachAid, pendingTurn);
    }
  }

  async function follow(url, body, pendingTurn, onNotSent) {
    return consumeStream(pendingTurn, (onEvent, signal) => streamPost(url, body, onEvent, signal), {
      isAttach: false,
      body,
      onNotSent,
    });
  }

  /** 接上整页或别处发起的在途流式回复（GET /api/chat/messages/:id/events?after=0），不重发、不重启。 */
  async function attachStreaming(messageId, pendingTurn) {
    if (sending || !Number.isSafeInteger(messageId) || messageId <= 0 || !pendingTurn) return;
    sending = true;
    abortSend = false;
    activeAssistantId = messageId;
    pendingTurn.pending = true;
    pendingTurn.detachedReply = false;
    if (pendingTurn.tone === 'interrupted') { pendingTurn.tone = ''; renderStream(); }
    draft.update({ busy: true });
    syncIdleHint();
    return consumeStream(
      pendingTurn,
      (onEvent, signal) => streamGet(`/api/chat/messages/${messageId}/events?after=${pendingTurn.after || 0}`, onEvent, signal),
      { isAttach: true },
    );
  }

  root.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (sending) { e.stopPropagation(); e.preventDefault(); void stopCurrent(); return; }
      if (drawerOpen && !isSideDocked()) { e.stopPropagation(); toggleHistory(false); }
      else if (!isSideDocked() && activeTopic) clearTopic();
    }
  });

  syncIdleHint();

  root.addEventListener('hakoniwa:kit-focus', ev => {
    explicitContext = ev.detail;
    explicitSceneKey = scopeKeyOf(getSceneContext());
    useContext(explicitContext);
  });
  function askWithContext(rawCtx = {}) {
    const ctx = typeof rawCtx === 'string' ? { prompt: rawCtx, focusInput: true } : (rawCtx || {});
    const { prompt = '', focusInput = true, autoSend = false } = ctx;
    if (sending) { toast('这一轮还在进行，结束后再换话题'); return; }
    const nextWsKey = workshopSlotKey(ctx);
    if (ctx.focus?.domain === 'workshop_quote' && hasDraft() && (!activeWorkshopKey || activeWorkshopKey !== nextWsKey)) {
      toast('已保留当前草稿，切回原会话后再引用');
      return null;
    }
    if (nextWsKey && activeWorkshopKey && nextWsKey !== activeWorkshopKey && hasDraft()) {
      saveWorkshopDraft(activeWorkshopKey);
      loadWorkshopDraft(nextWsKey, ctx);
    } else if (nextWsKey) {
      activeWorkshopKey = nextWsKey;
    }
    // 邮件「加入日历」是直接发送，不能把用户手上的另一条草稿或附件一起带走。
    // 台面卡没有预填句子；点另一项也不能把原有草稿换到它名下。
    const changingItem = (deskItem(ctx) || deskItem(draft.state)) && scopeKeyOf(ctx) !== scopeKeyOf(draft.state);
    const scopedPrompt = prompt && (ctx.preserveDraft || ctx.scope?.area === 'calendar' || bindsObject(ctx) || bindsObject(draft.state));
    if ((changingItem || scopedPrompt) && (draft.state.text !== prefill || draft.state.files.length || draft.state.uploading)) {
      keepUnscoped = !draft.state.scope;
      if (focusInput) input.focus();
      toast('保留了未发送的草稿，清空后可重新带入');
      return null;
    }
    explicitContext = ctx;
    explicitSceneKey = scopeKeyOf(getSceneContext());
    useContext(ctx);
    if (prompt) {
      prefill = prompt;
      draft.update({ text: prompt });
    }
    if (autoSend && prompt) {
      return submitMessage(prompt);
    }
    if (focusInput) {
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
    return null;
  }

  return {
    root,
    input,
    /** 呼出气泡时先取最近那段：「接着「…」」和「整页」打开的那一段从一开始就对得上；若该段末尾有在途流式回复自动展开续接 */
    prime({ reopened = false } = {}) {
      // 空白重开跟随当前台面或曲目，不复活临时点选的卡或另一版。未发草稿、附件和连续追问不换题。
      if (reopened && !sending && !input.value && !draft.state.files.length && !draft.state.uploading
          && (deskItem(explicitContext) || (explicitContext ? explicitContext.scope?.area : shellOf()?.dataset?.posture) === 'music')) {
        const scene = getSceneContext();
        if (!removedHere(scene)) resetContext(scene);
      } else if (reopened && !sending && getSceneContext()?.scope?.area === 'workshop') {
        syncWorkshopScene(getSceneContext(), { resetExplicit: false });
      }
      syncShell();
      queueSync();
      return ensureHistoryLoaded({ priming: true }).then(async () => {
        const lastTurn = turns[turns.length - 1];
        const shell = shellOf();
        const stillSummoned = !shell || shell.classList?.contains?.('is-chat-summoned');
        if (stillSummoned && !sending && lastTurn && lastTurn.role === 'nijika' && lastTurn.pending && Number.isInteger(lastTurn.id)) {
          await toggleHistory(true);
          void attachStreaming(lastTurn.id, lastTurn);
        }
        syncIdleHint();
      });
    },
    /** 从整页对话切到其它页面时同步全屏正开着的那一段，下次呼出气泡无缝接住，不再吃 60 秒旧缓存 */
    syncFromPage(id) {
      if (sending) return;
      ++loadSeq;
      loadedAt = 0;
      if (Number.isInteger(id)) {
        pagePreferredThread = id;
        freshNext = false;
        if (chatThread !== id) {
          chatThread = id;
          chatTitle = '';
          turns = [];
        }
        syncThreadRow();
        syncIdleHint();
      } else {
        pagePreferredThread = null;
      }
    },
    isFreshNext() { return freshNext; },
    /** 气泡→整页交接：若正在流式回复，静默断开气泡侧 SSE 消费（不断后端生成）并返回确定的会话编号 */
    detachForPage,
    invalidateHistory() { if (!sending) loadedAt = 0; },
    focusInput() {
      grow();
      input.focus();
      try { input.setSelectionRange(input.value.length, input.value.length); } catch { /* ignore */ }
    },
    /** 壳在 capture 阶段吃 Esc：回答中先停这一轮，别先收抽屉 */
    isSending() { return sending; },
    stopSending() { return stopCurrent(); },
    hasRemovedSource() { return removedSceneKey !== null && removedHere(getSceneContext()); },
    restoreSourceTopic(topic) {
      keepUnscoped = !topic;
      if (!topic) return resetContext(null);
      const song = isSong(topic);
      resetContext({ ...topic, area: song ? '同听音乐' : topic.focus.app_label || (topic.scope.area === 'books' ? '阅读' : '邮箱'),
        title: song ? `《${topic.focus.title}》` : topic.focus.title });
    },
    setSceneContext() {
      if (syncingScene) return;
      syncingScene = true;
      try {
        const scene = getSceneContext();
        if (syncWorkshopScene(scene, { resetExplicit: true })) return;
        if (!keepDraftScope(scene)) resetContext(scene);
      } finally {
        syncingScene = false;
      }
    },
    refreshSceneContext() {
      if (syncingScene) return;
      syncingScene = true;
      try {
        const scene = getSceneContext();
        if (syncWorkshopScene(scene, { resetExplicit: false })) return;
        if (!explicitContext && !keepDraftScope(scene)) useContext(scene);
      } finally {
        syncingScene = false;
      }
    },
    setPresence(label) {
      presenceLabel = cleanSpaceCopy(label || '同看 · 台面');
      presencePill.textContent = presenceLabel;
      // 换了界面：只有说话栏开着时才重算高度与播控抬升，平时收着零强制重排
      if (isSummoned()) {
        requestAnimationFrame(grow);
        queueSync();
      }
    },
    askWithContext,
    /** 在气泡里打开某一段对话（她先开口挂在左下角的那一句点「看看」、从整页对话回来）：摆上最后几句，直接能回；
     *  若最后一条回复仍在流式生成中，自动续接 /api/chat/messages/:id/events 实时出字。 */
    async openThread(id) {
      if (sending || !Number.isInteger(id)) return;
      freshNext = false;
      showEarlier = false;
      loadedHistory = true; loadedAt = Date.now();   // 接下来的一分钟里就认这一段，不再去问「当前这一段」
      try { await loadThread(id); } catch (e) { toast(e?.message || '这段对话没取到', 'error'); return; }
      const shell = shellOf();
      if (shell && !shell.classList?.contains?.('is-chat-summoned')) return;
      await toggleHistory(true);
      if (drawerOpen && pendingFollowupFor === id) scheduleBubbleFollowup(id, true);
      const lastTurn = turns[turns.length - 1];
      if (lastTurn && lastTurn.role === 'nijika' && lastTurn.pending && Number.isInteger(lastTurn.id)) {
        void attachStreaming(lastTurn.id, lastTurn);
      }
      syncIdleHint();
      input.focus();
    },
    /** 气泡正接着的那一段（没有就是 null） */
    thread() { return freshNext ? null : chatThread; },
    refreshIfIdle() {
      loadedAt = 0;
      void refreshBubble(chatThread);
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      removedSceneKey = null;
      clearTimeout(followupTimer);
      if (sending) void detachForPage();
      if (typeof window !== 'undefined' && window.removeEventListener) {
        window.removeEventListener('resize', onWinResize);
      }
      if (typeof document !== 'undefined' && document.removeEventListener) {
        document.removeEventListener('pointerdown', onDocPointerDown);
      }
    },
    openDrawer() {
      if (!drawerOpen) void toggleHistory(true);
    },
    closeDrawer() {
      if (drawerOpen) {
        toggleHistory(false);
        return true;
      }
      syncShell();
      return false;
    },
    isDrawerOpen() { return drawerOpen; },
  };
}
