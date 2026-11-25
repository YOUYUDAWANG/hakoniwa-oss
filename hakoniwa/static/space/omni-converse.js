// 底部共鸣对话舱（omni-converse.js）
// 设计准则：
// - 严格安放于三段式视口骨架第 3 行（grid-row: 3），物理上绝不悬浮遮挡第 2 行舞台的任何卡片或文字！
// - 常态保持克制单行胶囊（助手头像 + 实时同看/同听上下文签 + 自然输入框 + 「整页」入口 + 发送键）；
// - 发送或展开记录时，在舱体上方浮出可按 Esc 收起的半透对话卷轴。
// - 2026-11-16（计划阶段 2.2）：和整页对话是同一份对话，走 /api/chat/bubble。30 分钟内说过话就接着那一段，否则新开；
//   他在看哪一页、哪个东西只作这句话的附带信息，不再按页面话题切出一段段对话。用户 「用入口来区分形态吧 不要强行融合」：
//   气泡和整页是两个入口、两种样子，底下是同一份。
// - 2026-11-22（需求说明：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）：气泡是这段对话的小窗。
//   两边认同一个「当前这一段」（GET /api/chat/current：他最后说过话的那一段）；往上滚或点「前面 N 句」能看前几轮；
//   她给的选项卡就地点；她先开口的那一句在这里展开、直接回。两个入口照旧分开，没有融成一个面（）。

import { el, api, toast } from '../lib.js';
import { renderChatBody } from '../views/chat-core.js';
import { createConversationDraft, createDraftComposer } from './conversation-draft.js';
import { spIcon } from './space-icons.js';
import { cleanSpaceCopy, isFixtureMode } from './space-api.js';
import { waitedWords, blocksUnder } from './converse-core.js';
import { openSecretModal, openChoiceModal, openApprovalModal } from './chat-interact-modal.js';


/** 读 /api/chat 的事件流（SSE）：每来一条事件调 onEvent(名字, 数据)。不是 200 时按服务端的说明抛错（带 status）。 */
async function streamPost(url, body, onEvent) {
  const res = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!res.ok) {
    let data = {};
    try { data = await res.json(); } catch { /* 不是 JSON */ }
    throw Object.assign(new Error(data.detail || data.error || `HTTP ${res.status}`), { status: res.status, data });
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let cut;
    while ((cut = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      let name = 'message';
      let data = '';
      for (const line of block.split('\n')) {
        if (line.startsWith('event: ')) name = line.slice(7).trim();
        else if (line.startsWith('data: ')) data += line.slice(6);
      }
      if (data) onEvent(name, JSON.parse(data));
    }
  }
}

/** 一条消息里给人看的字（图、文件写成一个小标记） */
function partsText(parts = []) {
  return parts.map((p) => (p.type === 'text' ? p.text || '' : p.type === 'image' ? '〔图片〕' : p.type === 'file' ? `〔附件：${p.name || ''}〕` : ''))
    .filter(Boolean).join('\n').trim();
}

/** 她做的作品（parts 里的 page）：气泡上给「打开作品」 */
const creationsOf = (parts = []) => parts.filter((p) => p.type === 'page' && p.slug).map((p) => ({ kind: 'creation', id: p.slug }));
/** 她写过的页面（goto）和她答话里点到的地方（mention）：气泡上给「去看看」，点了才去，不自己跳 */
const placesOf = (parts = []) => {
  const seen = new Set();
  return parts.filter((p) => (p.type === 'goto' || p.type === 'mention') && typeof p.page === 'string' && !seen.has(p.page) && seen.add(p.page))
    .map((p) => ({ page: p.page, label: p.label || p.page, ...(p.date ? { date: p.date } : {}) }));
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
    min_select: Number(p.min_select || 1),
    state: p.state || 'open',
    chosen: String(p.chosen || ''),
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
    text: '帮我盯一下下周三示例大学发表的准备节奏，别漏了干事邮件里的要求。',
    at: '10:15',
  },
  {
    role: 'nijika',
    text: '放心交给我！示例联系人干事那封信我已经核对过了，你是第 3 顺位（15 分钟发表 + 5 分钟提问），教室有 USB-C 直连线。我已经把消融实验三列对照表铺在台面手稿夹里啦，下午顺着填完就能定稿~',
    at: '10:15',
  },
];

// 保留用户与助手原话（含换行、代码、编号），不再用正则改写对话文本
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
  return {
    id: m.id, role: 'nijika',
    text: cleanTalk(partsText(m.parts) || m.error || (m.status === 'stopped' ? '（这一轮停下了）' : m.status === 'streaming' ? '还在回答…' : '')),
    tone: m.status === 'failed' ? 'failed' : m.status === 'stopped' ? 'stopped' : 'ok',
    creations: creationsOf(m.parts), places: placesOf(m.parts), widgets: widgetsOf(m.parts),
    secrets: secretsOf(m.parts), suggestions: suggestionsOf(m.parts), approvals: approvalsOf(m.parts),
    mark: m.status === 'done' ? (m.mark || null) : undefined,   // 他在这句话上点的：got 懂我 / missed 没懂 / dont 别发这种；undefined 是这句不能点
  };
};
// 她说的每一句话都能点一下告诉她落没落到心里（2026-11-22，后端 hakoniwa/growth.py；整页对话里是同一组词）
const MARK_WORDS = [['got', '懂我'], ['missed', '没懂'], ['dont', '别发这种']];
const WINDOW_TURNS = 24;   // 小窗里最多往上看这么多句；再早的到整页对话去翻

export function createOmniConverse({ onRunFinished = null, onOpenPage = null, getSceneContext = () => null, draft = createConversationDraft() } = {}) {
  let presenceLabel = '同看 · 台面';
  let activeTopic = null; // { area, title, prompt }
  let drawerOpen = false;
  let sending = false;
  let turns = isFixtureMode() ? [...FIXTURE_TURNS] : [];
  let loadedHistory = false;
  let chatThread = null;    // 接着哪一段对话（整页对话里的同一段）；null = 下一句新开一段
  let chatTitle = '';
  let freshNext = false;    // 点了「新的一段」：下一句不接最近那段
  let showEarlier = false;  // 往上看前几轮（这段对话的小窗）；收起气泡就回到只摆眼前这一来一回
  let waitTimer = null;
  let fixtureTimer = null;
  let activeAssistantId = null;   // 这一轮 assistant 消息 id（start 事件带来），用来 POST /stop
  let stopHook = null;            // 夹具模式下临时挂上的停下逻辑
  let abortSend = false;          // 回车后、start/stopHook 还没就绪时按 Esc：先本地停住，别只 toast 却一直 sending
  let explicitContext = null;
  function markTurnStopped() {
    const pending = [...turns].reverse().find((t) => t.pending);
    if (pending) {
      pending.text = '（这一轮停下了）';
      pending.pending = false;
      pending.thinking = false;
      pending.tone = 'stopped';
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
  async function stopCurrent() {
    if (!sending) return;
    abortSend = true;
    if (stopHook) { await stopHook(); return; }
    const mid = activeAssistantId;
    if (!mid) {
      // 实测：回车后立刻 Esc 时 stopHook / assistant id 还没挂上，旧逻辑只 toast「稍等」却一直 sending，再按 Esc 也收不掉对话栏
      markTurnStopped();
      return;
    }
    try {
      await api(`/api/chat/messages/${mid}/stop`, { method: 'POST' });
      // 流结束的 finally 还会清 sending；这里先收抽屉，让下一键 Esc 直接收说话栏
      if (drawerOpen) toggleHistory(false);
      syncIdleHint();
    } catch (err) {
      toast(err?.message || '没停下来', 'error');
    }
  }
  function useContext(ctx) {
    if (!ctx) return;
    // 他在看哪一页、哪个东西：不再按它切出一段段对话（计划阶段 2.2），但从这一页的话题说的那一句照旧隔离：
    // 她只围绕这一页答，不读无关的日记、健康、位置（2026-11-16 需求说明：「同一段，那句照旧隔离」）
    const scope = ctx.scope || {area:ctx.area || 'desk',object:ctx.title || ''};
    draft.update({topic:{area:ctx.area,title:ctx.title},scope,focus:ctx.focus || {app_label:ctx.area,title:ctx.title}});
    input.placeholder=scope.area==='music' ? `聊《${ctx.focus?.title || ctx.title || '这首歌'}》…` : '说点什么…';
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
    onclick: () => {
      draft.update({ topic: null });
    },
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
  const idleHint = el('p', { class: 'sp-omni-idle-hint', hidden: true, onclick: () => { if (!sending && !drawerOpen && turns.length) toggleHistory(true); } }, '回车发送 · Esc 收起');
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
  // 「整页」：先弄清气泡接着的是哪一段，再去整页打开同一段（2026-11-16 本地实测：还没说话就点「整页」，
  // 那时还没取过最近那段，整页开的是新对话，而发出去的话会接进最近那段，两边对不上）
  async function openPage() {
    toggleHistory(false);
    await ensureHistoryLoaded();
    if (onOpenPage) onOpenPage();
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

  const root = el('footer', { class: 'sp-omni-dock', role: 'region', 'aria-label': '箱庭对话栏' },
    chatSheet,
    idleHint,
    tray, bar,
  );

  bindDrop(root);
  draft.subscribe(s => { activeTopic = s.topic; syncTopicUi(); if (isSummoned()) queueSync(); });

  function syncTopicUi() {
    if (!activeTopic) {
      topicChip.hidden = true;
      presencePill.hidden = false;
      return;
    }
    presencePill.hidden = true;
    topicChip.hidden = false;
    topicChip.replaceChildren(
      // 页面本身当话题时 area 和 title 是同一个名字（2026-11-15 体验审查：「当下台面 · 当下台面」），只写一遍
      el('span', {}, !activeTopic.title || activeTopic.title === activeTopic.area
        ? (activeTopic.area || activeTopic.title || '关于')
        : `${activeTopic.area || '关于'} · ${activeTopic.title}`),
      spIcon('close'),
    );
  }

  let loadSeq = 0;   // 呼出时取「当前这一段」和点「看看」打开某一段可能前后脚：后发的那次说了算
  async function loadThread(id, seq = ++loadSeq) {
    const full = await api(`/api/chat/threads/${id}?limit=40`);
    if (seq !== loadSeq) return;
    const msgs = full?.messages || [];
    const byId = new Map(msgs.map((m) => [m.id, m]));
    const path = [];
    for (let m = msgs[msgs.length - 1]; m; m = m.parent_id != null ? byId.get(m.parent_id) : null) path.unshift(m);
    const switched = chatThread !== id;
    chatThread = id;
    chatTitle = full?.thread?.title || '';
    syncThreadRow();
    if (!sending || switched) turns = path.slice(-WINDOW_TURNS).map(turnOf);
  }
  // 「当前这一段」：30 分钟内有动静的次对话接着聊；闲置后自动回到常驻主对话「助手」（main=1）
  let loadedAt = 0;
  async function ensureHistoryLoaded() {
    if (isFixtureMode() || freshNext) { syncIdleHint(); return; }
    if (loadedHistory && Date.now() - loadedAt < 60_000) { syncIdleHint(); return; }
    loadedHistory = true;
    loadedAt = Date.now();
    const seq = ++loadSeq;
    try {
      const cur = await api('/api/chat/current?main=1');
      if (seq !== loadSeq) return;
      const target = (cur?.thread && cur.fresh) ? cur.thread : (cur?.main_thread || null);
      if (!target) {
        chatThread = null; chatTitle = '';
        if (!sending) turns = [];
        syncThreadRow(); syncIdleHint();
        return;
      }
      await loadThread(target.id, seq);
      syncIdleHint();
    } catch { loadedHistory = false; }
  }

  // 一轮渲染好就留着节点：边出字边重画时，前面展开过的长回复不会被收回去。
  // 「已经 N 秒」不进 key：每秒变一次就会整颗气泡拆重建，连同 syncShell 摘掉再挂透明度，看起来一直闪。
  function turnNode(t) {
    const isLatestTurn = turns[turns.length - 1] === t;
    const openCards = (t.widgets || []).some((w) => w.state === 'open') || (t.secrets || []).some((s) => s.state === 'open');
    const key = `${t.pending ? 'p' : 'd'}|${t.thinking ? 't' : ''}|${t.tone || ''}|${t.text}|${bubbleExpanded ? 'x' : 'c'}|${isLatestTurn ? 'l' : ''}|${JSON.stringify(t.creations || [])}|${JSON.stringify(t.places || [])}|${JSON.stringify(t.widgets || [])}|${JSON.stringify(t.secrets || [])}|${JSON.stringify(t.approvals || [])}|${JSON.stringify(t.suggestions || [])}|${JSON.stringify(t.secretSent || [])}|${t.mark ?? ''}|${openCards && sending ? 'b' : ''}`;
    if (t.node && t.nodeKey === key) {
      syncWaitedSpan(t);
      return t.node;
    }
    const cls = `sp-turn is-${t.role}${t.pending ? ' is-pending' : ''}${t.thinking ? ' is-thinking' : ''}${t.tone && t.tone !== 'ok' ? ` is-${t.tone}` : ''}${t.role === 'nijika' && bubbleExpanded ? ' is-expanded' : ''}`;
    const kids = [];
    if (t.role === 'user' && (t.secretSent || []).length) {
      for (const ss of t.secretSent) {
        kids.push(el('div', { class: 'sp-turn-secret-sent' },
          spIcon('lock', 'sp-turn-ico'),
          el('span', {}, `已安全递交「${ss.label}」`),
          el('small', {}, ss.from_vault ? '来自保险箱' : ss.saved_to_vault ? '已存保险箱' : '用完即焚')));
      }
    }
    // 她说完的话按 Markdown 排版（分段、列表、加粗）；你的话和还在出的字按原样
    if (t.text || t.pending || t.thinking || !(t.secretSent || []).length) {
      const body = t.role === 'nijika' && !t.pending ? renderChatBody(t.text) : t.text;
      // 还没出正文：前面一颗跳动的小点、一行淡字（和整页对话等她时是同一个样子）
      const textEl = el('div', { class: 'sp-turn-text' }, t.thinking ? el('span', { class: 'sp-turn-dot', 'aria-hidden': 'true' }) : null, body);
      if (t.pending) {
        const waitedEl = el('span', { class: 'sp-turn-waited num', hidden: !t.waited });
        if (t.waited) waitedEl.textContent = t.waited;
        t.waitedEl = waitedEl;
        textEl.append(waitedEl);
      } else {
        t.waitedEl = null;
      }
      kids.push(textEl);
    }
    if (!t.pending) {
      for (const w of t.widgets || []) kids.push(widgetNode(t, w));
      for (const s of t.secrets || []) kids.push(secretNode(t, s));
      for (const a of t.approvals || []) kids.push(approvalNode(t, a));
      if (isLatestTurn) {
        for (const sg of t.suggestions || []) {
          if ((sg.state || 'open') === 'open' && sg.items?.length) kids.push(suggestionsNode(sg));
        }
      }
    }
    // 「打开作品」「去…看看」：一行淡金的字（和整页对话回复下面那一行同一个样子），点了才去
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
    if (links.length) kids.push(el('div', { class: 'sp-turn-links' }, ...links));
    // 内部草稿挡掉的回复：就地「再说一次」，不用自己重打
    if (t.role === 'nijika' && !t.pending && t.tone === 'blocked') {
      kids.push(el('button', {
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
    // 这句话落没落到心里：没点过是三个淡字（悬停或点到这句时才出来），点过的留一个小字，再点一下收回
    if (t.role === 'nijika' && !t.pending && t.id != null && t.mark !== undefined && (!t.tone || t.tone === 'ok')) {
      const chosen = MARK_WORDS.find(([v]) => v === t.mark);
      kids.push(el('div', { class: `sp-turn-marks${chosen ? ' is-chosen' : ''}`, role: 'group', 'aria-label': '这句话怎么样' },
        ...(chosen
          ? [el('button', { type: 'button', class: `sp-turn-mark is-on is-${chosen[0]}`, title: '点一下收回', onclick: () => { void setMark(t, ''); } }, chosen[1])]
          : MARK_WORDS.map(([v, word]) => el('button', { type: 'button', class: 'sp-turn-mark', onclick: () => { void setMark(t, v); } }, word)))));
    }
    t.node = el('div', { class: cls }, el('div', { class: 'sp-turn-bubble' }, ...kids));
    t.nodeKey = key;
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

  // 她给的选项卡：单选就地点；多选可勾选提交；多题问卷或弹窗模式居中弹出光学选择框
  function widgetNode(t, w) {
    if (w.state === 'answered') return el('p', { class: 'sp-turn-settled' }, `已选：${w.chosen || '已回应'}`);
    if (w.state !== 'open') return el('p', { class: 'sp-turn-settled is-dismissed' }, `已略过：${w.prompt}`);
    const disabled = sending || t.id == null;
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
              onDismiss: () => { void dismissWidgetInBubble(t, w); },
            });
          } }, '打开选择框')));
    }
    if (w.mode === 'multi') {
      const selected = new Set();
      const submitBtn = el('button', {
        type: 'button', class: 'sp-turn-opt is-primary', disabled: true,
        onclick: () => {
          const vals = [...selected];
          if (vals.length < Math.max(1, w.min_select || 1)) return;
          const summary = vals.map((v) => w.options.find((o) => o.value === v)?.label || v).join('、');
          void submitWidgetPayload(t, w, { values: vals, summary });
        },
      }, `至少选 ${Math.max(1, w.min_select || 1)} 项`);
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
            const ok = selected.size >= Math.max(1, w.min_select || 1);
            submitBtn.disabled = disabled || !ok;
            submitBtn.textContent = selected.size > 0 ? `确认提交（${selected.size} 项）` : `至少选 ${Math.max(1, w.min_select || 1)} 项`;
          },
        }, o.label);
        return b;
      });
      return el('div', { class: 'sp-turn-widget', role: 'group', 'aria-label': w.prompt || '多选' },
        w.prompt ? el('p', { class: 'sp-turn-widget-prompt' }, w.prompt, el('span', { class: 'sp-turn-card-badge' }, '可多选')) : null,
        el('div', { class: 'sp-turn-opts' }, ...optBtns),
        el('div', { class: 'sp-turn-opts' },
          submitBtn,
          el('button', { type: 'button', class: 'sp-turn-custom-btn', disabled, onclick: () => { void dismissWidgetInBubble(t, w); } }, '略过')));
    }
    const optsRow = el('div', { class: 'sp-turn-opts' }, ...w.options.map((o) => el('button', {
      type: 'button',
      class: `sp-turn-opt${o.style === 'primary' || o.recommended ? ' is-primary' : o.style === 'danger' ? ' is-danger' : ''}`,
      disabled,
      onclick: () => { void pickOption(t, w, o); },
    }, o.label)));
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
            if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); sendCust(); }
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
      return el('p', { class: 'sp-turn-settled' }, `已拍板：${a.title}${a.result ? `（${a.result}）` : ''}`);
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
            onDecided: (lbl) => {
              a.state = 'decided';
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
    streamBox.replaceChildren(...turns.slice(from).map(turnNode));
    if (showEarlier && atBottom) streamBox.scrollTop = streamBox.scrollHeight;   // 正看着最后一句：新出的字跟着走；往上翻着就不动他
    // 最后一条回复默认八行；装不下就地「展开 / 收起」，不跳整页。小窗里不截（本来就能滚）
    const replies = streamBox.querySelectorAll?.('.sp-turn.is-nijika') || [];
    const replyTurn = replies[replies.length - 1];
    const reply = replyTurn?.querySelector?.('.sp-turn-bubble');
    const text = reply?.querySelector?.('.sp-turn-text');
    replyTurn?.classList?.toggle('is-expanded', bubbleExpanded);
    replyTurn?.classList?.add('is-last');
    const long = !showEarlier && Boolean(text) && (bubbleExpanded || text.scrollHeight > text.clientHeight + 4);
    reply?.classList?.toggle('is-long', long);
    moreBtn.textContent = bubbleExpanded ? '收起' : '展开';
    moreBtn.title = bubbleExpanded ? '收起长回复' : '在气泡里展开';
    if (reply?.append) { reply.append(closeBtn); if (long) reply.append(moreBtn); else moreBtn.remove?.(); }
    queueSync();
  }
  // 在这一叠上往上滚：把前几轮接上来
  streamBox.addEventListener('wheel', (e) => {
    if (!showEarlier && e.deltaY < -4 && tailStart() > 0) revealEarlier();
  }, { passive: true });

  // 说话栏或气泡开着时，真被它压到的台面内容退掉，收起就回来。不在后面铺一层暗，也不按矩形去裁：
  // 按矩形裁会把一句话切成一半亮一半暗（agy 验收）。哪几块算被压到，见 converse-core.js 的 blocksUnder。
  let stageWatch = null;
  let syncQueued = false;
  const underTracked = new Set();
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
  // 歌词换行是先跳位置再用动画补回去，滚动那一刻量到的还是旧位置，所以动画走完再量一次
  let settleTimer = null;
  function onStageScroll() {
    queueSync();
    clearTimeout(settleTimer);
    settleTimer = setTimeout(queueSync, 480);
  }
  function overlayBox() {
    const parts = [
      bar,
      !idleHint.hidden ? idleHint : null,
      (tray.childElementCount ?? tray.children?.length ?? 0) > 0 ? tray : null,
      drawerOpen ? chatSheet : null,
    ];
    let top = Infinity, bottom = -Infinity, left = Infinity, right = -Infinity;
    for (const part of parts) {
      const r = part?.getBoundingClientRect?.();
      if (!r || r.width <= 0 || r.height <= 0) continue;
      if (r.top < top) top = r.top;
      if (r.bottom > bottom) bottom = r.bottom;
      if (r.left < left) left = r.left;
      if (r.right > right) right = r.right;
    }
    if (!Number.isFinite(top)) return null;
    // 上左右留 10px 呼吸，底沿严贴输入栏下沿：位于说话栏正下方的听歌播放条 / 唱机舱绝不误伤
    return { top: top - 10, bottom, left: left - 10, right: right + 10 };
  }
  function syncShell() {
    const shell = shellOf();
    if (!shell || !shell.querySelectorAll) return;
    const active = isSummoned(shell);
    shell.classList.toggle('is-bubble-open', drawerOpen);
    const stage = shell.querySelector('.sp-stage-main');
    // 她答完台面可能重画、切界面会换一批节点、歌词会往上滚：说话栏或气泡开着时盯着舞台，动了就重新标一遍
    if (active && stage && !stageWatch && typeof MutationObserver === 'function') {
      stageWatch = new MutationObserver(queueSync);
      stageWatch.observe(stage, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-mode', 'hidden'] });
      stage.addEventListener?.('scroll', onStageScroll, true);
    } else if (!active && stageWatch) {
      stageWatch.disconnect();
      stageWatch = null;
      stage?.removeEventListener?.('scroll', onStageScroll, true);
      clearTimeout(settleTimer);
    }
    // 只改有差的节点：先全摘再全挂会让 opacity 过渡每秒闪一下（等回复计时曾每秒调 renderStream）
    const prev = new Set([...underTracked, ...shell.querySelectorAll('.is-under-bubble')]);
    const next = new Set();
    if (active && stage) {
      const box = overlayBox();
      if (box) {
        const scrolls = (node) => {
          if (typeof getComputedStyle !== 'function') return false;
          const flow = getComputedStyle(node).overflowY;
          return flow === 'auto' || flow === 'scroll';
        };
        const stageHeight = stage.getBoundingClientRect().height || 1;
        for (const node of blocksUnder(stage, box, { stageHeight, scrolls })) next.add(node);
      }
    }
    for (const node of prev) {
      if (!next.has(node)) {
        node.classList.remove('is-under-bubble');
        underTracked.delete(node);
      }
    }
    for (const node of next) {
      if (!prev.has(node)) node.classList.add('is-under-bubble');
      underTracked.add(node);
    }
  }
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('resize', () => { if (isSummoned()) queueSync(); });
  }
  root.addEventListener('animationend', () => { if (isSummoned()) queueSync(); });

  async function toggleHistory(open) {
    drawerOpen = Boolean(open) && turns.length > 0;
    chatSheet.hidden = !drawerOpen;
    if (!drawerOpen) { bubbleExpanded = false; showEarlier = false; }
    syncIdleHint();
    if (drawerOpen) renderStream();
    else syncShell();
  }
  // 点到气泡和输入栏以外的地方就收起（不用专门去点叉）；点在气泡自己的光学弹窗里不收起
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('pointerdown', (e) => {
      if (e.target?.closest?.('dialog.sp-chat-modal')) return;
      if (drawerOpen && !sending && root.isConnected && !root.contains(e.target)) toggleHistory(false);
    });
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
    useContext(explicitContext || getSceneContext());
    const snap = draft.take();
    const files = snap.files;
    const topicSnap = snap.topic;
    draft.update({ busy: true });
    input.value = '';
    activeTopic = null;   // 话题已经带进这一轮；气泡只留眼前这一来一回
    syncTopicUi();

    // 加载历史也是异步操作，先锁住发送，避免快速连按提交两次。
    // 若气泡抽屉此刻正展开在某段对话上（用户看着这段在回话），直接回进眼前这段，不暗中切走。
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    if (!(drawerOpen && chatThread && !freshNext)) {
      await ensureHistoryLoaded();   // 先知道接着哪一轮聊，再把这句放上去
    }
    if (abortSend) { abortSend = false; return; }
    for (const sg of turns[turns.length - 1]?.suggestions || []) sg.state = 'dismissed';
    turns.push({ role: 'user', text: [raw, ...files.map(f => `〔附件：${f.name}〕`)].filter(Boolean).join('\n') });
    const pendingTurn = { role: 'nijika', text: '正在想…', pending: true, thinking: true };
    turns.push(pendingTurn);
    await toggleHistory(true);
    if (abortSend) { abortSend = false; markTurnStopped(); return; }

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
    const scene = presenceLabel.replace(/^同[看听]\s*·\s*/, '');
    const focusCtx = {
      app_label: `箱庭空间 · ${scene}`.slice(0, 40),
      ...(topicSnap ? { title: topicSnap.title, subtitle: topicSnap.area } : {}),
    };
    const body = {
      text: raw,
      file_ids: files.map((f) => f.id),
      focus: draft.state.focus || focusCtx,
      ...(draft.state.scope ? { scope: draft.state.scope } : {}),
      ...(sessionStorage.getItem('hk.music.session') ? { music_session: sessionStorage.getItem('hk.music.session') } : {}),
      ...(sessionStorage.getItem('hk.space.session') ? {
        space_session: sessionStorage.getItem('hk.space.session'),
        space_surface: sessionStorage.getItem('hk.space.surface') || '',
      } : {}),
      ...(freshNext || !chatThread ? { fresh: freshNext } : { thread_id: chatThread }),
    };
    await follow('/api/chat/bubble', body, pendingTurn, () => draft.restore(snap));
  }

  // 点了她给的一个选项：这一下就是你的回答，她接着往下说（和整页对话里点那张卡是同一个接口）
  async function pickOption(t, w, o) {
    await submitWidgetPayload(t, w, { value: o.value, label: o.label, summary: o.label });
  }

  async function submitWidgetPayload(t, w, sub) {
    if (sending || draft.state.busy || t.id == null || w.state !== 'open') return;
    sending = true;
    abortSend = false;
    activeAssistantId = null;
    draft.update({ busy: true });
    const before = { state: w.state, chosen: w.chosen };
    const summary = sub.summary || sub.label || sub.value || (sub.values || []).join('、') || '已提交';
    Object.assign(w, { state: 'answered', chosen: summary });
    for (const sg of t.suggestions || []) sg.state = 'dismissed';
    const mine = { role: 'user', text: summary };
    const pendingTurn = { role: 'nijika', text: '正在想…', pending: true, thinking: true };
    turns.push(mine, pendingTurn);
    renderStream();
    const payload = {
      widget_id: w.id,
      ...(sub.value ? { value: sub.value } : {}),
      ...(sub.values ? { values: sub.values } : {}),
      ...(sub.answers ? { answers: sub.answers } : {}),
      ...(sub.custom ? { custom: sub.custom } : {}),
      ...(sub.label ? { label: sub.label } : {}),
    };
    await follow(`/api/chat/messages/${t.id}/widget`, payload, pendingTurn, (e) => {
      const why = e?.data?.error;
      Object.assign(w, why === 'dismissed' ? { state: 'dismissed', chosen: '' } : why === 'already_answered' ? {} : before);
      turns = turns.filter((x) => x !== mine);
      renderStream();
    });
  }

  async function dismissWidgetInBubble(t, w) {
    if (t.id == null || w.state !== 'open') return;
    const before = w.state;
    w.state = 'dismissed';
    renderStream();
    try {
      await api(`/api/chat/messages/${t.id}/widget`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ widget_id: w.id, dismiss: true }),
      });
    } catch (e) {
      w.state = before;
      renderStream();
      toast(e?.message || '没能略过', 'error');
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
    const pendingTurn = { role: 'nijika', text: '正在想…', pending: true, thinking: true };
    turns.push(mine, pendingTurn);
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
    const pendingTurn = { role: 'nijika', text: '正在想…', pending: true, thinking: true };
    turns.push(mine, pendingTurn);
    await toggleHistory(true);
    const scene = presenceLabel.replace(/^同[看听]\s*·\s*/, '');
    await follow('/api/chat/bubble/secret', {
      label: labelText,
      ...(opts.secretName ? { secret_name: opts.secretName } : {}),
      ...(opts.useVault ? { use_vault: true } : { value: opts.value }),
      save_to_vault: Boolean(opts.saveToVault),
      ...(opts.note ? { note: opts.note } : {}),
      focus: draft.state.focus || { app_label: `箱庭空间 · ${scene}`.slice(0, 40) },
      ...(draft.state.scope ? { scope: draft.state.scope } : {}),
      ...(freshNext || !chatThread ? { fresh: freshNext } : { thread_id: chatThread }),
    }, pendingTurn, () => {
      turns = turns.filter((x) => x !== mine);
      renderStream();
    });
  }

  // 一句发出去以后盯着她这一轮：边出边画，答完落定。气泡里说的话和点的选项都走这里
  async function follow(url, body, pendingTurn, onNotSent) {
    let submitted = false;
    try {
      const startedAt = Date.now();
      waitTimer = setInterval(() => {
        const next = waitedWords(Date.now() - startedAt);
        if (next === (pendingTurn.waited || '')) return;
        pendingTurn.waited = next;
        paintWaited(pendingTurn);
      }, 1000);
      let final = null;
      await streamPost(url, body, (name, data) => {
        if (name === 'start') {
          submitted = true;
          activeAssistantId = data?.assistant?.id ?? null;
          chatThread = data?.thread?.id ?? chatThread;
          chatTitle = data?.thread?.title || chatTitle;
          freshNext = false;
          loadedHistory = true; loadedAt = Date.now();
          syncThreadRow();
          if (abortSend && activeAssistantId != null) {
            const stopId = activeAssistantId;
            abortSend = false;
            api(`/api/chat/messages/${stopId}/stop`, { method: 'POST', body: '{}' }).catch((err) => {
              toast(`没停下来：${err?.message || '请重试'}`, 'error');
            });
          }
        } else if (name === 'nijika') {
          pendingTurn.thinking = !data?.text;
          pendingTurn.text = cleanTalk(data?.text || [data?.said, data?.status].filter(Boolean).join('\n') || '正在想…');
          pendingTurn.creations = creationsOf(data?.ops || []);
          renderStream();
        } else if (name === 'title' && data?.title) {
          chatTitle = data.title;
          syncThreadRow();
        } else if (name === 'done' || name === 'error') {
          final = data?.message || null;
        }
      });
      if (!final) throw new Error('这一轮的结果没收到，到整页对话里看看');
      pendingTurn.id = final.id ?? null;
      pendingTurn.creations = creationsOf(final.parts);
      pendingTurn.places = placesOf(final.parts);
      pendingTurn.widgets = widgetsOf(final.parts);
      pendingTurn.secrets = secretsOf(final.parts);
      pendingTurn.suggestions = suggestionsOf(final.parts);
      pendingTurn.approvals = approvalsOf(final.parts);
      pendingTurn.mark = final.status === 'done' ? (final.mark || null) : undefined;
      if (final.status === 'failed') {
        pendingTurn.text = cleanTalk(final.error || '这一轮没跑通，再说一次就行');
        pendingTurn.tone = 'failed';
      } else {
        pendingTurn.text = cleanTalk(partsText(final.parts) || (final.status === 'stopped' ? '（这一轮停下了）' : ''));
        pendingTurn.tone = final.status === 'stopped' ? 'stopped' : 'ok';
      }
      pendingTurn.pending = false;
      pendingTurn.thinking = false;
      renderStream();
      if (onRunFinished) onRunFinished(final.parts || []);
    } catch (e) {
      const busy = e?.status === 409;
      const steerAid = busy ? e?.data?.assistant_id : null;
      const steerText = typeof body?.text === 'string' ? body.text.trim() : '';
      if (busy && steerAid && steerText) {
        try {
          await api(`/api/chat/messages/${steerAid}/steer`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text: steerText }),
          });
          pendingTurn.text = '已插话补充进她正在答的那一轮，稍后会在对话里汇总回复。';
          pendingTurn.pending = false;
          pendingTurn.thinking = false;
          pendingTurn.tone = 'ok';
          loadedAt = 0;
          renderStream();
          toast('已把这句补进当前回复');
          return;
        } catch { /* 插话失败再退回下面的忙碌提示 */ }
      }
      pendingTurn.text = busy ? cleanSpaceCopy(e?.data?.detail || '') || '上一轮还在回复，稍等片刻或去整页对话补充一句。'
        : submitted ? `这轮回复暂时没取到（${cleanSpaceCopy(e.message || '请稍后再试')}），到整页对话里能看到。`
          : `这句没送到（${cleanSpaceCopy(e.message || '请稍后再试')}）。再发一次就行。`;
      pendingTurn.pending = false;
      pendingTurn.thinking = false;
      pendingTurn.tone = 'failed';
      renderStream();
      if (busy) loadedAt = 0;
      if (!submitted) onNotSent?.(e);
      if (!busy) toast('发送未完成，请稍后重试', 'error');
    } finally {
      clearInterval(waitTimer); waitTimer = null;
      pendingTurn.waited = '';
      sending = false;
      activeAssistantId = null;
      draft.update({ busy: false });
      renderStream();
      syncIdleHint();
      input.focus();
    }
  }

  root.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (sending) { e.stopPropagation(); e.preventDefault(); void stopCurrent(); return; }
      if (drawerOpen) { e.stopPropagation(); toggleHistory(false); }
      else if (activeTopic) draft.update({ topic: null });
    }
  });

  syncIdleHint();

  return {
    root,
    input,
    /** 呼出气泡时先取最近那段：「接着「…」」和「整页」打开的那一段从一开始就对得上；返回 Promise 方便呼出后再次对焦 */
    prime() {
      syncShell();
      queueSync();
      return ensureHistoryLoaded().then(() => { syncIdleHint(); });
    },
    invalidateHistory() { if (!sending) loadedAt = 0; },
    focusInput() {
      input.focus();
      try { input.setSelectionRange(input.value.length, input.value.length); } catch { /* ignore */ }
    },
    /** 壳在 capture 阶段吃 Esc：回答中先停这一轮，别先收抽屉 */
    isSending() { return sending; },
    stopSending() { return stopCurrent(); },
    setPresence(label) {
      if (!sending) { explicitContext=null; useContext(getSceneContext()); }
      requestAnimationFrame(grow);
      presenceLabel = cleanSpaceCopy(label || '同看 · 台面');
      presencePill.textContent = presenceLabel;
      // 换了界面：等新的一幕放上去，再重新算哪几块被说话栏或气泡压到
      if (isSummoned()) queueSync();
    },
    askWithContext(ctx = {}) {
      const {area='',title='',prompt='',focusInput=true,autoSend=false}=ctx;
      if (sending) { toast('这一轮还在进行，结束后再换话题'); return; }
      explicitContext=ctx;useContext(ctx);
      if (title) {
        draft.update({ topic: { area: cleanSpaceCopy(area), title: cleanSpaceCopy(title) } });
      }
      if (prompt) {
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
    },
    /** 在气泡里打开某一段对话（她先开口挂在左下角的那一句点「看看」、从整页对话回来）：摆上最后几句，直接能回。
     *  取那段对话时服务端顺手把它记成看过了。 */
    async openThread(id) {
      if (sending || !Number.isInteger(id)) return;
      freshNext = false;
      showEarlier = false;
      loadedHistory = true; loadedAt = Date.now();   // 接下来的一分钟里就认这一段，不再去问「当前这一段」
      try { await loadThread(id); } catch (e) { toast(e?.message || '这段对话没取到', 'error'); return; }
      await toggleHistory(true);
      syncIdleHint();
      input.focus();
    },
    /** 气泡正接着的那一段（没有就是 null） */
    thread() { return freshNext ? null : chatThread; },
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
