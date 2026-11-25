// 伴侣聊天的唯一实现（2026-11-08）：今天页的内嵌聊天和 #/chat 全屏页都用它，壳各自搭。
// 之前 butler.js 的 askBox 和 chat.js 各写了一遍（复制约 600 行），现在只剩这一份：
// 消息流、输入舱、附件、深想/随手记模式、发送与停下、实时进度、历史会话切换、撤销。
// 要你定的事不在聊天流里画整张卡（2026-11-10）：只留一行指向「等你定」，卡片在 views/say-card.js。
// 前端不再拼提示词：按钮只传意图（runIntent），提示词在服务端 brain/intents.py。
import { el, api, clock, cleanPreview, humanizeText, toast, icon } from '../lib.js';
import { marked } from '../vendor/marked.esm.js';
import DOMPurify from '../vendor/purify.es.js';
import { openImageViewer } from '../image-viewer.js';
import { hkIcon, nijikaAvatarSvg, getTimeOfDayMood } from './butler.js';
import { getButlerDisplayName } from '../spatial.js';
import { skin } from './os-skin.js';
import { animateTicketEject } from './os-motion.js';
import { mountCurtainProgress, isWorktreeDispatchItem } from './os-preview-win.js';

const _skinSenderNodes = new Set();
let _skinListenerBound = false;
function butlerSenderNode() {
  const fmt = () => skin.fullName();
  const s = el('strong', { class: 'owui-sender-name' }, fmt());
  _skinSenderNodes.add(s);
  if (!_skinListenerBound && typeof window !== 'undefined') {
    _skinListenerBound = true;
    window.addEventListener('hk-skin-change', () => {
      const name = fmt();
      for (const node of _skinSenderNodes) {
        if (node.isConnected) node.textContent = name;
        else _skinSenderNodes.delete(node);
      }
    });
  }
  return s;
}

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

export const LABEL = {
  goals: '目标', goal_logs: '进展', people: '人', interactions: '往来', promises: '约定', life_events: '经历', journal: '日记',
  health_metrics: '身体数据', health_records: '体检和就医', conclusions: '领域结论', accounts: '账户', balance_snapshots: '余额快照', transactions: '流水',
  budgets: '月度预算', documents: '证件与合同', devices: '实体设备', excerpts: '摘抄',
};
// 记录落在哪一页：管家直接办好的事，卡片上给一个「去看看」（2026-11-09 vision「结果可查看与纠正」：原来只能撤销，看不到改了哪条）
const PAGE_OF = {
  goals: ['goals', '目标'], goal_logs: ['goals', '目标'], people: ['people', '人脉'], interactions: ['people', '人脉'], promises: ['people', '人脉'],
  life_events: ['life', '轨迹'], journal: ['life', '轨迹'], excerpts: ['life', '轨迹'], conclusions: ['life', '轨迹'], documents: ['life', '轨迹'],
  health_metrics: ['health', '健康'], health_records: ['health', '健康'],
  accounts: ['finance', '账本'], balance_snapshots: ['finance', '账本'], transactions: ['finance', '账本'], budgets: ['finance', '账本'],
  devices: ['resources', '资源'], quotas: ['resources', '资源'],
};
const FACT = { decision: '决定', constraint: '约束', verified: '已验证', failure: '失败经验', next: '待办', background: '背景' };
const short = (v) => { const s = typeof v === 'string' ? v : JSON.stringify(v); return s.length > 60 ? s.slice(0, 57) + '…' : s; };
const pairs = (data) => Object.entries(data || {}).map(([k, v]) => `${k} ${short(v)}`).join('，');

export function actionText(a) {
  if (!a) return '';
  if (a.type === 'add') return `新增「${LABEL[a.collection] || a.collection}」：${pairs(a.data)}`;
  if (a.type === 'update') return `修改「${LABEL[a.collection] || a.collection}」#${a.id}：${pairs(a.data)}`;
  if (a.type === 'goal_steps_add') return `给目标拆 ${(a.steps || []).length} 个步骤：${(a.steps || []).map((s) => s.title).join('、')}`;
  if (a.type === 'goal_step_done') return '勾掉一个目标步骤';
  if (a.type === 'mail_done') return `把 ${(a.ids || []).length} 封信的待办标成处理了`;
  if (a.type === 'merge_people') return `合并联系人 #${a.drop_id} → #${a.keep_id}`;
  if (a.type === 'nenrin_fact') return `写入年轮「${a.project}」（${FACT[a.category] || a.category}）：${a.text}`;
  if (a.type === 'dispatch') return `派发给 Agent（${a.project}）：${a.task}`;
  if (a.type === 'inquire') return a.context ? `回答后：${a.context}` : '';
  return '';
}

/** 把事件流里的增量并进最近一次快照，返回给 onTick 用的「增强快照」；没有新信息时返回 null。node 可直接测。
 *  两种来源：老的类型化 delta / tool（带 offset，按位置拼）和标准 AG-UI 的 TEXT_MESSAGE_* / TOOL_CALL_*（按先后拼）。
 *  快照永远是真相：新快照一到，增量状态清零；工具按 step+name 去重。 */
export function createTypedMerge() {
  let last = null, text = '', typed = false, done = [], active = null;
  const callNames = new Map();   // AG-UI toolCallId → 工具名，结果事件里要用
  const base = () => String(last?.live?.partial_text ?? '');
  const logOf = () => (Array.isArray(last?.tool_log) ? last.tool_log : []);
  const known = (e, d) => e.step === d.step && e.name === d.name;
  const view = () => {
    if (!last) return null;
    const log = logOf();
    const live = { ...(last.live || {}), partial_text: typed ? text : base(), active_tool: active };
    if (active) live.phase = 'tool';
    else if (live.phase === 'tool') live.phase = 'thinking';
    if (!active && live.partial_text && live.phase === 'thinking') live.phase = 'responding';
    return { ...last, live, tool_log: done.length > log.length ? done : log };
  };
  const finishTool = (d, ok, label) => {
    if (logOf().some((e) => known(e, d)) || done.some((e) => known(e, d))) { if (active?.step === d.step) active = null; return null; }
    done = [...(done.length > logOf().length ? done : logOf()), { step: d.step, name: d.name, label: label ?? d.label, ok }];
    if (active?.step === d.step) active = null;
    return view();
  };
  return {
    snapshot(run) { last = run; text = base(); typed = false; done = []; active = run?.live?.active_tool || null; },
    delta(d) {
      if (!last || !d || typeof d.text !== 'string') return null;
      const next = d.reset ? d.text : (Number.isInteger(d.offset) ? (typed ? text : base()).slice(0, d.offset) + d.text : (typed ? text : base()));
      if (next === (typed ? text : base())) return null;
      text = next; typed = true;
      return view();
    },
    tool(d) {
      if (!last || !d) return null;
      if (d.done) return finishTool(d, d.ok !== false);
      if (active && active.step === d.step && active.name === d.name) return null;
      active = { name: d.name, label: d.label, step: d.step };
      return view();
    },
    agui(ev) {
      if (!last || !ev) return null;
      switch (ev.type) {
        case 'TEXT_MESSAGE_START': text = ''; typed = true; return view();
        case 'TEXT_MESSAGE_CONTENT': text = (typed ? text : base()) + String(ev.delta || ''); typed = true; return view();
        case 'TOOL_CALL_START': {
          const meta = ev.rawEvent || {};
          callNames.set(ev.toolCallId, { name: ev.toolCallName, step: meta.step, label: meta.label });
          if (active && active.step === meta.step && active.name === ev.toolCallName) return null;
          active = { name: ev.toolCallName, label: meta.label || ev.toolCallName, step: meta.step };
          return view();
        }
        case 'TOOL_CALL_RESULT': {
          const call = callNames.get(ev.toolCallId) || {};
          let body = {};
          try { body = JSON.parse(ev.content || '{}'); } catch { /* 结果只是成败和标签，解析不了就按成功算 */ }
          return finishTool({ name: call.name, step: body.step ?? call.step, label: body.label ?? call.label }, body.ok !== false, body.label ?? call.label);
        }
        default: return null;   // TEXT_MESSAGE_END / TOOL_CALL_END / CUSTOM / RUN_*：快照会带上最终状态
      }
    },
  };
}

// 等一轮跑完：优先 SSE（服务端每次快照变化推一次 run 事件，另有 delta/tool/item/ask/done 类型化事件），断了就退回轮询。
// 传 parseEvent 就改走 `?protocol=ag-ui`：标准 AG-UI 事件（RUN_STARTED、TEXT_MESSAGE_*、TOOL_CALL_*、STATE_SNAPSHOT、RUN_FINISHED），
// 整页对话用这条；气泡和别处不传，照旧。
export async function waitRun(id, onTick, { signal, parseEvent } = {}) {
  if (typeof EventSource !== 'undefined') {
    try {
      return await new Promise((resolve, reject) => {
        const es = new EventSource(`/api/butler/runs/${id}/events${parseEvent ? "?protocol=ag-ui" : ""}`);
        let tick = 0;
        const timer = setTimeout(() => { es.close(); reject(new Error('连接超时')); }, 30 * 60 * 1000);
        const abort = () => { close(); reject(new DOMException('已离开对话', 'AbortError')); };
        const close = () => { clearTimeout(timer); es.close(); signal?.removeEventListener('abort', abort); };
        signal?.addEventListener('abort', abort, {once:true});
        if (signal?.aborted) { abort(); return; }
        const merge = createTypedMerge();
        const fire = (run) => { if (run && run.status === 'running' && onTick) onTick(tick++, run); };
        const onSnapshot = (run) => {
          merge.snapshot(run);
          if (run.status !== 'running') { close(); resolve(run); } else if (onTick) onTick(tick++, run);
        };
        if (parseEvent) {
          es.addEventListener('message', (event) => {
            let ev;
            try { ev = parseEvent(event.data); } catch (e) {
              // 认不出的增量帧跳过；快照坏了就退回轮询
              let type = ''; try { type = JSON.parse(event.data)?.type; } catch { /* 不是 JSON */ }
              if (type === 'STATE_SNAPSHOT') { close(); reject(e); }
              return;
            }
            try {
              if (ev.type === 'STATE_SNAPSHOT') onSnapshot(ev.snapshot.run);
              else fire(merge.agui(ev));
            } catch (e) { close(); reject(e); }
          });
        } else {
          es.addEventListener('run', (event) => { try { onSnapshot(JSON.parse(event.data)); } catch (e) { close(); reject(e); } });
          // 类型化事件（delta / tool）：快照之间也能把新增的字和工具步骤送到界面。
          es.addEventListener('delta', (event) => { try { fire(merge.delta(JSON.parse(event.data))); } catch { /* 坏帧不打断 */ } });
          es.addEventListener('tool', (event) => { try { fire(merge.tool(JSON.parse(event.data))); } catch { /* 坏帧不打断 */ } });
        }
        es.onerror = () => { close(); reject(new Error('连接中断')); };
      });
    } catch (e) { if (signal?.aborted) throw e; /* 用轮询拿回结果，不重新提交 */ }
  }
  for (let i = 0; i < 1800; i += 1) {
    if (signal?.aborted) throw new DOMException("已离开对话", "AbortError");
    const r = await api(`/api/butler/runs/${id}`);
    if (r.status !== 'running') return r;
    if (onTick) onTick(i, r);
    await new Promise((ok) => setTimeout(ok, i < 30 ? 500 : 1500));
  }
  throw new Error('管家思考超时，稍后可在设置页查看运行结果');
}

// ---- Open WebUI 风格的图标（原 butler.js，搬到这里） ----
export const OWUI_SVGS = {
  sendArrow: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="currentColor" class="owui-svg-16"><path fill-rule="evenodd" d="M8 14a.75.75 0 0 1-.75-.75V4.56L4.03 7.78a.75.75 0 0 1-1.06-1.06l4.5-4.5a.75.75 0 0 1 1.06 0l4.5 4.5a.75.75 0 0 1-1.06 1.06L8.75 4.56v8.69A.75.75 0 0 1 8 14Z" clip-rule="evenodd"/></svg>',
  stopSquare: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.3" stroke="currentColor" class="owui-svg-18"><path stroke-linecap="round" stroke-linejoin="round" d="M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"/><path stroke-linecap="round" stroke-linejoin="round" d="M9 9.563C9 9.252 9.252 9 9.563 9h4.874c.311 0 .563.252.563.563v4.874c0 .311-.252.563-.563.563H9.564A.562.562 0 0 1 9 14.437V9.564z"/></svg>',
  plusAlt: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.1" stroke="currentColor" class="owui-svg-16"><path stroke-linecap="round" stroke-linejoin="round" d="M12 4.5v15m7.5-7.5h-15"/></svg>',
  copy: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor" class="owui-svg-14"><path d="M16 1H4c-1.1 0-2 .9-2 2v14h2V3h12V1zm3 4H8c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z"/></svg>',
  editPencil: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.8" stroke="currentColor" class="owui-svg-14"><path stroke-linecap="round" stroke-linejoin="round" d="M16.862 4.487l1.687-1.688a1.875 1.875 0 112.652 2.652L6.832 19.82a4.5 4.5 0 01-1.897 1.13l-2.685.8.8-2.685a4.5 4.5 0 011.13-1.897L16.863 4.487zm0 0L19.5 7.125"/></svg>',
  regenerate: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.9" stroke="currentColor" class="owui-svg-14"><path stroke-linecap="round" stroke-linejoin="round" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>',
  check: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.4" stroke="currentColor" class="owui-svg-14"><path stroke-linecap="round" stroke-linejoin="round" d="M5 13l4 4L19 7"/></svg>',
  chevronDown: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.2" stroke="currentColor" class="owui-svg-14"><path stroke-linecap="round" stroke-linejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5"/></svg>',
  xMark: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.2" stroke="currentColor" class="owui-svg-14"><path stroke-linecap="round" stroke-linejoin="round" d="M6 18 18 6M6 6l12 12"/></svg>',
  sidebar: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.8" stroke="currentColor" class="owui-svg-16"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9 4v16"/></svg>',
  controls: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.8" stroke="currentColor" class="owui-svg-16"><path stroke-linecap="round" stroke-linejoin="round" d="M10.5 6h9.75M10.5 6a1.5 1.5 0 1 1-3 0m3 0a1.5 1.5 0 1 0-3 0M3.75 6H7.5m3 12h9.75m-9.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-3.75 0H7.5m9-6h3.75m-3.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-9.75 0h9.75"/></svg>',
  newChat: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.8" stroke="currentColor" class="owui-svg-16"><path stroke-linecap="round" stroke-linejoin="round" d="m16.862 4.487 1.687-1.688a1.875 1.875 0 1 1 2.652 2.652L10.582 16.07a4.5 4.5 0 0 1-1.897 1.13L6 18l.8-2.685a4.5 4.5 0 0 1 1.13-1.897l8.932-8.931Zm0 0L19.5 7.125M18 14v4.75A2.25 2.25 0 0 1 15.75 21H5.25A2.25 2.25 0 0 1 3 18.75V8.25A2.25 2.25 0 0 1 5.25 6H10"/></svg>',
  arrowDown: '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2.2" stroke="currentColor" class="owui-svg-16"><path stroke-linecap="round" stroke-linejoin="round" d="M19.5 13.5 12 21m0 0-7.5-7.5M12 21V3"/></svg>',
  doubleCheck: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 11" fill="none" class="tg-checks-svg"><path d="M1.5 5.8L4.8 9.1L11.2 1.8" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round"/><path d="M6.2 6.8L8.6 9.1L14.8 1.8" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  replyArrow: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="owui-svg-14"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>',
  tailLeft: '<svg viewBox="0 0 11 20" width="11" height="20" class="tg-bubble-tail is-left" aria-hidden="true"><path d="M11 0v20H0c3.8-1.4 7.6-5.2 9.4-11.5C10.2 5.6 10.8 2.8 11 0z" fill="currentColor"/></svg>',
  tailRight: '<svg viewBox="0 0 11 20" width="11" height="20" class="tg-bubble-tail is-right" aria-hidden="true"><path d="M0 0v20h11c-3.8-1.4-7.6-5.2-9.4-11.5C.8 5.6.2 2.8 0 0z" fill="currentColor"/></svg>',
};

export function owuiIcon(name, cls = '') {
  const s = el('span', { class: ('hk-svg-ico ' + cls).trim(), 'aria-hidden': 'true' });
  s.innerHTML = OWUI_SVGS[name] || OWUI_SVGS.check;
  return s;
}

function attachBubbleDoubleTapReaction(bubbleEl) {
  bubbleEl.addEventListener('dblclick', (e) => {
    if (e.target.closest('button, a, input, summary, details')) return;
    let badge = bubbleEl.querySelector('.tg-reaction-pill');
    if (badge) {
      badge.classList.add('is-leaving');
      setTimeout(() => badge.remove(), 180);
    } else {
      badge = el('button', {
        type: 'button',
        class: 'tg-reaction-pill',
        title: '双击取消回应',
        onclick: (ev) => {
          ev.stopPropagation();
          badge.classList.add('is-leaving');
          setTimeout(() => badge.remove(), 180);
        },
      }, '❤️');
      bubbleEl.append(badge);
    }
  });
}

// ---- 正文：Markdown（marked + DOMPurify，本地托管固定版本），长回复折叠 ----
marked.setOptions({ gfm: true, breaks: true });
// picture / source / video / audio 和 srcset / poster / background：都能让浏览器自己去外面取东西，回复里用不着（2026-11-15，和下面的图片规则一起加的）
const PURIFY = { USE_PROFILES: { html: true }, FORBID_TAGS: ['style', 'script', 'iframe', 'form', 'input', 'picture', 'source', 'video', 'audio'], FORBID_ATTR: ['style', 'onerror', 'onload', 'srcset', 'poster', 'background'] };

// 她回复里的图（2026-11-15，需求说明：「我说的发图是它没法发图给我」）：只显示箱庭自己的两种地址——她画过的图、
// 和云端替她存下的图。别的 <img> 不留：外链图片一加载，对方服务器就知道他什么时候在看、从哪个地址来。
// 要在放进页面之前挑：<img> 一进当前文档的 innerHTML 浏览器就开始取图，所以先在 DOMParser 的文档里处理（那里不会发请求）。
// 外链改成一条可点的链接；其余的（data:、没改写干净的本机路径）直接去掉。点图在新标签页看原图。
const OWN_IMAGE = /^\/api\/(?:nijika\/drawings\/\d+\/image|chat\/files\/[\w-]+)$/;
function keepOwnImages(html) {
  if (!/<img/i.test(html)) return html;
  const doc = new DOMParser().parseFromString(html, 'text/html');
  for (const img of [...doc.body.querySelectorAll('img')]) {
    const src = img.getAttribute('src') || '';
    const alt = img.getAttribute('alt') || '';
    if (OWN_IMAGE.test(src)) {
      const pic = doc.createElement('img');
      pic.setAttribute('src', src);
      pic.setAttribute('alt', alt);
      pic.setAttribute('loading', 'lazy');
      if (img.closest('a')) { img.replaceWith(pic); continue; }   // 已经包在链接里的不再套一层
      const link = doc.createElement('a');
      link.setAttribute('href', src);
      link.setAttribute('class', 'chat-img');
      link.append(pic);
      img.replaceWith(link);
    } else if (/^https?:\/\//i.test(src) && !img.closest('a')) {
      const link = doc.createElement('a');
      link.setAttribute('href', src);
      link.textContent = alt || '图片链接';
      img.replaceWith(link);
    } else {
      const holder = img.parentElement;
      img.remove();
      if (holder && holder.tagName === 'P' && !holder.textContent.trim() && !holder.children.length) holder.remove();   // 不留一个空段落
    }
  }
  return doc.body.innerHTML;
}

const LONG_REPLY_CHARS = 420;

export function renderChatBody(rawText) {
  const cleaned = humanizeText(rawText || '').trim();
  if (!cleaned) return el('p', { class: 'chat-p meta' }, '（已完成处理）');
  const box = el('div', { class: 'chat-md' });
  let html = '';
  try { html = keepOwnImages(DOMPurify.sanitize(marked.parse(cleaned), PURIFY)); } catch { html = ''; }
  if (!html) {
    for (const line of cleaned.split('\n')) if (line.trim()) box.append(el('p', { class: 'chat-p' }, line));
    return box;
  }
  box.innerHTML = html;
  for (const a of box.querySelectorAll('a')) {
    const href = a.getAttribute('href') || '';
    if (!/^(https?:|mailto:|#|\/)/i.test(href)) { a.removeAttribute('href'); continue; }
    a.target = '_blank'; a.rel = 'noopener';
  }
  for (const p of box.querySelectorAll('p')) p.classList.add('chat-p');
  // 她发的图点了在本页放大，不开新标签页：装到主屏的箱庭里新开的一页没有返回，看完回不来（2026-11-16 用户）
  box.addEventListener('click', (e) => {
    const a = e.target.closest?.('a.chat-img');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;   // ⌘ 点、中键照旧在新标签开
    e.preventDefault();
    openImageViewer(a.getAttribute('href'), a.querySelector('img')?.getAttribute('alt') || '');
  });
  // 长回复先显示开头几行、底部渐隐，点「展开全文」看完（2026-11-09 用户：查证出来一大串长字很难看）。
  // 原来按段落数（>7）折叠，一个很长的列表只算一段，折不住；改成按字数判断。
  if (cleaned.length > LONG_REPLY_CHARS) {
    box.classList.add('is-collapsible', 'is-collapsed');
    const toggle = el('button', { type: 'button', class: 'chat-more-btn', 'aria-expanded': 'false', onclick: () => {
      const collapsed = box.classList.toggle('is-collapsed');
      toggle.textContent = collapsed ? '展开全文' : '收起';
      toggle.setAttribute('aria-expanded', String(!collapsed));
    } }, '展开全文');
    return el('div', { class: 'chat-md-wrap' }, box, toggle);
  }
  return box;
}

// Open WebUI StatusHistory + 4-Verb Stationery Tool Stage：思考与调工具时展示具象文具动作徽章与时间轴
export function renderOwuiStatusHistory(initialLog = [], { isRunning = false, statusText = '' } = {}) {
  let list = Array.isArray(initialLog) ? [...initialLog] : [];
  let running = Boolean(isRunning);
  let showTimeline = false;
  if (!running && !list.length) return null;
  const root = el('div', { class: 'owui-status-history' });
  const verbBadge = el('span', { class: 'owui-tool-verb-badge', hidden: true });
  const descSpan = el('span', { class: 'status-description' + (running ? ' shimmer' : '') });
  const chevronSpan = owuiIcon('chevronDown', 'owui-status-chevron');
  const timelineBox = el('div', { class: 'owui-status-timeline', hidden: true });
  const toggleBtn = el('button', { type: 'button', class: 'owui-status-btn', 'aria-expanded': 'false', onclick: () => {
    if (!list.length) return;
    showTimeline = !showTimeline;
    toggleBtn.setAttribute('aria-expanded', showTimeline ? 'true' : 'false');
    timelineBox.hidden = !showTimeline;
  } }, verbBadge, descSpan, chevronSpan);
  const syncView = (customDesc = '') => {
    descSpan.classList.toggle('shimmer', running);
    const latestTool = list.length ? list[list.length - 1] : null;
    const latestVerb = latestTool ? skin.classifyTool(
      (typeof latestTool === 'string' ? latestTool : (latestTool?.name || latestTool?.tool || '')),
      (typeof latestTool === 'object' ? (latestTool?.label || '') : ''),
    ) : null;
    if (latestVerb) {
      verbBadge.hidden = false;
      verbBadge.setAttribute('data-verb', latestVerb.kind || latestVerb.verb || 'work');
      verbBadge.textContent = `${latestVerb.icon} ${latestVerb.badge || latestVerb.verb || '处理中'}`;
    } else {
      verbBadge.hidden = true;
    }
    if (customDesc) descSpan.textContent = customDesc;
    else if (running && latestTool) {
      const stepName = typeof latestTool === 'string' ? latestTool : (latestTool.label || latestTool.name || latestVerb?.verb || '处理记录');
      descSpan.textContent = `正在${stepName}（第 ${list.length} 步）…`;
    } else if (running) descSpan.textContent = statusText || `${skin.name()}正在思考与翻阅记录…`;
    else if (list.length) {
      const uniq = [...new Set(list.map((t) => (typeof t === 'string' ? t : (t?.label || t?.name || '处理记录'))))];
      descSpan.textContent = `已完成 ${list.length} 步档案操作（${uniq.slice(0, 2).join('、')}${uniq.length > 2 ? '等' : ''}）`;
    } else descSpan.textContent = '已完成思考';
    chevronSpan.hidden = list.length === 0;
    const shouldShowTimeline = showTimeline || (running && list.length > 0);
    timelineBox.hidden = !shouldShowTimeline;
    toggleBtn.setAttribute('aria-expanded', String(showTimeline && list.length > 0));
    timelineBox.replaceChildren(...list.map((t, idx) => {
      const v = skin.classifyTool(
        (typeof t === 'string' ? t : (t?.name || t?.tool || '')),
        (typeof t === 'object' ? (t?.label || '') : ''),
      );
      const baseLabel = (typeof t === 'object' ? (t.label || t.name) : t) || '操作';
      const detailBit = (t.detail && !String(baseLabel).includes(t.detail))
        ? `：${cleanPreview(t.detail).slice(0, 36)}` : '';
      return el('div', { class: 'owui-timeline-row' + (t.ok === false ? ' is-err' : ''), 'data-verb': v.kind || v.verb || 'work' },
        el('span', { class: 'owui-timeline-dot', 'aria-hidden': 'true' }),
        idx < list.length - 1 ? el('span', { class: 'owui-timeline-line', 'aria-hidden': 'true' }) : null,
        el('span', { class: 'owui-timeline-verb-tag' }, `${v.icon} ${v.badge || v.verb || '处理中'}`),
        el('span', { class: 'status-description' }, `${t.ok === false ? '!' : '✓'} ${baseLabel}${detailBit}`));
    }));
  };
  syncView(statusText);
  root.append(toggleBtn, timelineBox);
  root.updateLive = ({ statusText: nextText = '', toolLog: nextLog = null, done = false } = {}) => {
    if (Array.isArray(nextLog)) list = [...nextLog];
    running = !done;
    syncView(nextText);
  };
  return root;
}

function isProbeTurn(t) {
  const s = String(t?.display_input || t?.input || '').trim();
  if (!s) return false;
  if (s.startsWith('【验收】')) return true;
  return /^(?:这是.{0,12}上线验收|做一个上线验收用的)|[a-z0-9]-acceptance-[a-z0-9]|printf chat-ui-ok/.test(s.slice(0, 400));
}

export function buildThreads(chatTurns) {
  const rawTurns = Array.isArray(chatTurns) ? chatTurns : [];
  const turns = rawTurns
    .filter((t) => t && (
      t.display_input || t.input || t.answer || t.context_question
      || (Array.isArray(t.items) && t.items.length > 0)
      || (Array.isArray(t.tool_log) && t.tool_log.length > 0)
      || (Array.isArray(t.attachments) && t.attachments.length > 0)
      || t.status === 'running' || t.status === 'failed'
    ))
    .sort((a, b) => a.id - b.id);
  const byId = new Map(turns.map((t) => [t.id, t]));
  const rootOf = (t) => {
    let cur = t;
    const seen = new Set([cur.id]);
    if (cur.root_id) return cur.root_id;
    while (cur.thread_id && byId.has(cur.thread_id) && !seen.has(cur.thread_id)) { seen.add(cur.thread_id); cur = byId.get(cur.thread_id); }
    return cur.id;
  };
  const groups = new Map();
  for (const t of turns) { const rid = rootOf(t); if (!groups.has(rid)) groups.set(rid, []); groups.get(rid).push(t); }
  const threads = [];
  for (const [rootId, list] of groups.entries()) {
    // 整段用户话都是验收话：不当成用户本人的会话列表项（2026-11-16 ）
    const userTurns = list.filter((t) => t.display_input || t.input);
    if (userTurns.length && userTurns.every(isProbeTurn)) continue;
    const first = list[0], last = list[list.length - 1];
    const title = cleanPreview(first.display_input || first.input || first.context_question || jobDisplayText(first.job) || first.label || `与${getButlerDisplayName()}的对话`).slice(0, 26) || `与${getButlerDisplayName()}的对话`;
    threads.push({ rootId, lastId: last.id, title, turns: list, updatedAt: last.started_at });
  }
  threads.sort((a, b) => b.lastId - a.lastId);
  return threads;
}

const jobWaitText = (job) => {
  const n = skin.name();
  const map = {
    intake: `${n}正在帮你把这句话归档进「箱庭」`,
    organize: `${n}正在巡检年轮与信件、帮你整理记录并梳理缺口问题`,
    mentor: `${n}正在帮你理清当下的处境与头绪`,
    backfill: `${n}正在从年轮帮你回填人物与重要经历`,
    inspect: `${n}正在只读查证并为你重新解释`,
    ask: `${n}正在思考并查阅相关记录`,
  };
  return map[job] || `${n}正在思考`;
};
const JOB_BADGE = { intake: '随手记', organize: '主动整理', mentor: '理清思绪', inspect: '查证', backfill: '回填档案' };
const jobDisplayText = (job) => {
  const n = skin.name();
  const map = {
    organize: `让${n}主动整理 & 问我`,
    mentor: `找${n}理理思绪`,
    backfill: '从年轮回填人物与经历',
  };
  return map[job] || '';
};
const THREADED_JOBS = ['ask', 'intake', 'mentor', 'organize', 'backfill', 'inspect'];
const STATUS_LABEL = { done: '已记录', later: '已延后', rejected: '不再处理', failed: '未办成', partial: '部分完成', undone: '已撤销' };

/**
 * 建一个聊天核心。
 * opts.turns：/api/butler 的 chat_turns；opts.pendingItems：等用户定的建议和叩问；
 * opts.emptyStage()：当前会话没有消息时渲染什么；opts.onThreadsChange()：会话列表变了（壳用来刷新侧栏）；
 * opts.onItemsChange(list)：事项状态变了；opts.onChange()：这一轮产出了记录，页面看板该刷新。
 */
export function createChatCore(opts = {}) {
  const { onChange = null, onThreadsChange = null, onItemsChange = null, emptyStage = null, reloadPage = null, pendingHost = null } = opts;
  // 「等你定」在哪：桌面窗口切页签，经典页去 #/chat 的「等你定」
  const openDecisions = opts.onOpenDecisions || (() => { location.hash = '#/chat?tab=decide'; });
  const sayRef = (text) => el('button', { type: 'button', class: 'say-ref', onclick: () => openDecisions() }, el('span', { 'aria-hidden': 'true' }, '→ '), text, el('span', { 'aria-hidden': 'true' }, ' ›'));
  let threads = buildThreads(opts.turns || []);
  let pendingItems = Array.isArray(opts.pendingItems) ? [...opts.pendingItems] : [];
  const visibleItems = new Map();
  const rememberItems = (list) => {
    for (const item of list || []) {
      if (item.isGap) continue;
      if (item.status === 'open') visibleItems.set(item.id, { id: item.id, revision: item.revision });
      else visibleItems.delete(item.id);
    }
  };
  rememberItems(pendingItems);

  let savedThreadPref = null;
  try { savedThreadPref = sessionStorage.getItem('nijika-active-thread'); } catch { /* ignore */ }
  let activeRootId = null;
  if (savedThreadPref === 'new') activeRootId = null;
  else if (savedThreadPref && threads.some((t) => String(t.rootId) === savedThreadPref)) activeRootId = Number(savedThreadPref);
  else if (threads.length) activeRootId = threads[0].rootId;
  const getActiveThread = () => threads.find((t) => t.rootId === activeRootId) || null;
  let thread = getActiveThread() ? getActiveThread().lastId : null;
  let depthMode = 'auto';
  let intakeMode = false;
  let replyTarget = null;
  let focusContext = null;
  let dismissedFocusKey = '';
  let activeRunId = null;
  let lastUserInputText = '';
  let running = false;
  const disposers = [];

  const focusContextKey = (ctx) => (
    ctx && (ctx.title || ctx.app_id)
      ? `${ctx.app_id || ''}:${ctx.kind || ''}:${ctx.id || ''}:${ctx.title || ''}`
      : ''
  );

  // ---- 输入舱 ----
  const cleanPlaceholder = () => `和${skin.name()}聊聊…`;
  const defaultPlaceholder = () => (intakeMode ? '随手记：直接输入，按 Enter 归档…' : cleanPlaceholder());
  const input = el('textarea', { id: 'butler-input', rows: 1, placeholder: cleanPlaceholder(), 'aria-label': cleanPlaceholder() });
  const composerTopSlot = el('div', { class: 'owui-composer-top' });
  const focusPill = el('div', { class: 'owui-focus-pill', hidden: true, role: 'status', 'aria-label': '当前专注上下文' });
  const replyBanner = el('div', { class: 'nijika-reply-banner', hidden: true });
  const topExtraSlot = el('div', { hidden: true });
  composerTopSlot.append(focusPill, replyBanner, topExtraSlot);

  const getActiveFocusContext = () => {
    const k = focusContextKey(focusContext);
    if (!k || k === dismissedFocusKey) return null;
    return { ...focusContext };
  };

  const renderFocusPill = () => {
    const active = getActiveFocusContext();
    if (!active || !active.title) {
      focusPill.hidden = true;
      focusPill.replaceChildren();
      return;
    }
    const kindLabelMap = {
      goal: '目标',
      project: '项目',
      mail: '信件',
      person: '人物',
      transaction: '流水',
      life_event: '经历',
      journal: '手记',
      conclusion: '结论',
      making: '制物长文',
      app: '当前窗口',
    };
    const badgeText = active.app_label || kindLabelMap[active.kind] || '专注中';
    focusPill.hidden = false;
    focusPill.replaceChildren(
      el('span', { class: 'owui-focus-pill-badge' }, `当前看着 · ${badgeText}`),
      el('span', { class: 'owui-focus-pill-title' }, active.title),
      el('button', {
        type: 'button',
        class: 'owui-focus-pill-close',
        title: '本轮不附带此上下文',
        'aria-label': '移除当前专注上下文',
        onclick: () => {
          dismissedFocusKey = focusContextKey(focusContext);
          renderFocusPill();
        },
      }, '×'),
    );
  };

  const setFocusContext = (nextCtx) => {
    if (!nextCtx || (!nextCtx.title && !nextCtx.app_id)) {
      focusContext = null;
      dismissedFocusKey = '';
      renderFocusPill();
      return;
    }
    const prevKey = focusContextKey(focusContext);
    focusContext = { ...nextCtx };
    const nextKey = focusContextKey(focusContext);
    if (nextKey !== prevKey) dismissedFocusKey = '';
    renderFocusPill();
  };

  const setReplyTarget = (target, prefill = '') => {
    replyTarget = target;
    if (!target) {
      replyBanner.hidden = true;
      replyBanner.replaceChildren();
      input.placeholder = defaultPlaceholder();
      return;
    }
    replyBanner.hidden = false;
    replyBanner.replaceChildren(
      el('span', { class: 'nijika-reply-tag' }, `↩ 正在回答${skin.name()}（${target.area || '确认'}）：`),
      el('span', { class: 'nijika-reply-q' }, `「${target.title}」`),
      el('button', { type: 'button', class: 'nijika-reply-close', title: '取消', onclick: () => setReplyTarget(null) }, '× 取消'));
    input.placeholder = '直接输入回答，按 Enter 发送…';
    if (prefill) input.value = prefill;
    input.focus();
  };

  // ---- 消息流 ----
  const streamEl = el('div', { class: 'nijika-chat-stream', role: 'log', 'aria-live': 'polite' });
  const scrollToLatest = (smooth = true) => {
    requestAnimationFrame(() => {
      const target = opts.scroller || streamEl;
      try { target.scrollTo({ top: target.scrollHeight, behavior: smooth ? 'smooth' : 'auto' }); } catch { target.scrollTop = target.scrollHeight; }
    });
  };
  const markLatest = () => {
    for (const prev of streamEl.querySelectorAll('.chat-msg.is-latest')) prev.classList.remove('is-latest');
    const all = streamEl.querySelectorAll('.chat-msg');
    if (all.length) all[all.length - 1].classList.add('is-latest');
  };

  const copyWithFeedback = async (btnEl, text) => {
    try {
      await navigator.clipboard?.writeText(String(text || '').trim());
      const prev = btnEl.innerHTML;
      btnEl.innerHTML = OWUI_SVGS.check;
      toast('已复制到剪贴板');
      setTimeout(() => { btnEl.innerHTML = prev; }, 1400);
    } catch { toast('复制失败', 'error'); }
  };

  // 这一轮里的事项。还在等你定的只留一行指向「等你定」（整张卡在那边，不在气泡之间重复）；
  // 已经定过、她直接做了的，留一个状态条（能撤销的带撤销）。资料缺口（isGap，只有经典页有）不是 butler_items，仍在这里点选回答。
  const renderInlineItems = (itemsList, { compact = false } = {}) => {
    const arr = Array.isArray(itemsList) ? itemsList : [];
    rememberItems(arr);
    if (!arr.length) return null;
    return el('div', { class: 'nijika-inline-items' }, arr.map((i) => {
      const pending = i.status === 'open';
      if (pending && !i.isGap) return sayRef(`放进了「等你定」：${cleanPreview(i.title)}`);
      if (!pending && isWorktreeDispatchItem(i)) {
        return mountCurtainProgress(i, {
          compact: true,
          onCompleted: () => {
            if (reloadPage) reloadPage();
            else if (onChange) onChange();
          },
        });
      }
      const isQ = i.action?.type === 'inquire';
      const label = pending ? (isQ ? '想向你确认' : '等你决定')
        : i.exec?.state === 'answered' ? (['failed', 'cancelled'].includes(i.exec?.processing_status) ? '回答已收到，后续处理未完成' : '回答已收到')
          : i.status === 'accepted' ? (i.exec?.state === 'queued' ? '已交给 agent' : '已处理') : (STATUS_LABEL[i.status] || i.status);
      const opts2 = pending ? (Array.isArray(i.action?.options) && i.action.options.length ? i.action.options.slice(0, 4) : (isQ ? [] : ['就按你说的办', '延后三天再看', '不用处理了'])) : [];
      return el('div', { class: 'chat-decision owui-inline-decision', 'data-item-id': i.id },
        el('div', { class: 'owui-decision-head' },
          el('strong', { class: 'owui-decision-title' }, i.title),
          el('span', { class: 'bento-status-pill' + (pending ? ' amber' : '') }, label, i.status === 'later' ? ` · ${i.snooze_until}` : '')),
        pending && i.why && !compact ? el('p', { class: 'chat-p meta' }, i.why) : null,
        pending && actionText(i.action) && !compact ? el('details', { class: 'q-more' }, el('summary', {}, '查看具体变更'), el('p', { class: 'meta' }, actionText(i.action))) : null,
        i.detail && !compact ? el('details', { class: 'q-more chat-detail-fold' },
          el('summary', {}, '依据'),
          el('div', { class: 'chat-detail-body' },
            renderChatBody(i.detail),
            el('div', { class: 'chat-footer-acts', style: 'margin-top:4px;' },
              el('button', { type: 'button', class: 'chat-act-btn', title: '复制内容', onclick: (e) => copyWithFeedback(i.detail, e.currentTarget) },
                el('span', { html: OWUI_SVGS.copy }), ' 复制')))) : null,
        pending && opts2.length ? el('div', { class: 'bento-quick-chips', style: 'margin-top:4px;' },
          ...opts2.map((opt, idx) => el('button', { type: 'button', class: 'bento-q-chip ' + (idx === 0 ? 'sage' : 'amber'),
            onclick: () => {
              if (i.isGap) {
                i.status = 'accepted';
                syncPendingTop();
                if (onItemsChange) onItemsChange(pendingItems);
                runPrompt(`你刚才主动向我确认（${i.kind || '日常'}）：「${i.title}」。\n我的回答是：「${opt}」。\n请按我的回答把对应信息整理归档。`, 'ask', 'auto');
              } else {
                runIntent({ kind: 'suggest_decide', item_id: i.id, answer: opt }, { display: opt, quoteTitle: i.title });
              }
            } }, idx === 0 && !isQ ? `✓ ${opt}` : opt))) : null,
        pending ? el('div', { class: 'chat-footer-acts', style: 'margin-top:4px;' },
          el('button', { type: 'button', class: 'chat-act-btn', onclick: () => setReplyTarget({ id: i.id, isGap: Boolean(i.isGap), area: i.kind || '确认', title: i.title }) }, '↩ 在这里回复'))
          : i.result ? el('p', { class: 'meta', style: 'margin:2px 0 0;' }, i.result) : null,
        (() => {
          const where = !pending && i.status !== 'undone' && ['add', 'update'].includes(i.action?.type) ? PAGE_OF[i.action.collection] : null;
          const undoBtn = !pending && i.can_undo ? el('button', { type: 'button', class: 'bento-undo-btn', onclick: async (e) => {
            e.currentTarget.disabled = true;
            try { await post(`/api/butler/items/${i.id}/undo`); toast('已撤销'); if (reloadPage) reloadPage(); else if (onChange) onChange(); } catch (err) { e.currentTarget.disabled = false; toast(err.message, 'error'); }
          } }, '撤销') : null;
          if (!where && !undoBtn) return null;
          return el('div', { class: 'chat-item-acts' },
            where ? el('a', { class: 'linkish', href: `#/${where[0]}` }, `在「${where[1]}」里看 ›`) : null,
            undoBtn);
        })());
    }));
  };

  const reconcileItems = (list) => {
    const updated = new Map((list || []).map((i) => [i.id, i]));
    pendingItems = pendingItems.map((i) => updated.get(i.id) || i).filter((i) => i.status === 'open');
    for (const i of list || []) if (i.status === 'open' && !pendingItems.some((p) => p.id === i.id) && i.mode === 'suggested') pendingItems.push(i);
    for (const th of threads) for (const turn of th.turns) turn.items = (turn.items || []).map((i) => updated.get(i.id) || i);
    rememberItems(list);
    if (onItemsChange) onItemsChange(pendingItems);
  };

  // 停下之后说清楚：停在哪、停下前已经生效了什么、原话还能接着做（2026-11-09 vision「用户取消或停止」：
  // 原来只写「已停下这一轮」，看不出改没改动记录）
  const stopSummary = (r, originalText) => {
    const its = r.items || [];
    const done = its.filter((i) => i.mode === 'done' && i.status !== 'undone');
    const asks = its.filter((i) => i.mode === 'suggested');
    const lines = [`已停下，跑了 ${r.steps || 0} 步。`];
    if (done.length) lines.push(`停下前已经办好 ${done.length} 件（见下方，能撤销）。`);
    if (asks.length) lines.push(`提出了 ${asks.length} 条建议，在等你定。`);
    if (!done.length && !asks.length) lines.push('没有改动任何记录。');
    const resume = originalText ? el('button', { type: 'button', class: 'chat-more-btn', onclick: () => { input.value = originalText; input.dispatchEvent(new Event('input')); input.focus(); } }, '接着做完') : null;
    return el('div', { class: 'chat-stop-summary' }, el('p', { class: 'meta' }, lines.join('')), resume);
  };

  // 跑完了但被用量上限截断（status=done 且带 error）：回答可能只说了一半，要明说，别让它看起来像完整答复
  // （2026-11-09 vision「失败不伪装成完成」：线上调度 #49 到了 15 万上限提前收尾，界面上看不出来）
  const cutNotice = (r) => {
    if (r.status !== 'done' || !r.error) return null;
    const resume = el('button', { type: 'button', class: 'chat-more-btn', onclick: () => { input.value = '接着把刚才没说完的说完'; input.dispatchEvent(new Event('input')); input.focus(); } }, '接着说完');
    return el('div', { class: 'chat-stop-summary chat-cut-notice' }, el('p', { class: 'meta' }, `${r.error}，上面的回答可能不完整。`), resume);
  };

  const renderReplyDetail = (detailText) => {
    const s = String(detailText || '').trim();
    if (!s) return null;
    return el('details', { class: 'q-more chat-reply-detail' },
      el('summary', {}, '依据'),
      renderChatBody(s));
  };

  const renderTurnNodes = (t) => {
    const userText = (t.display_input || t.input || jobDisplayText(t.job) || t.label || '对话') + ((t.attachments || []).length ? '\n附件：' + t.attachments.map((a) => a.name).join('、') : '');
    lastUserInputText = userText;
    const jobBadge = t.job && t.job !== 'ask' ? (JOB_BADGE[t.job] || t.label) : null;
    const userMeta = el('span', { class: 'tg-msg-meta is-user num' },
      jobBadge ? el('span', { class: 'tg-job-chip' }, jobBadge) : null,
      t.started_at ? el('span', { class: 'tg-msg-time' }, clock(t.started_at)) : null,
      owuiIcon('doubleCheck', 'tg-checks'));
    const userBubble = el('div', { class: 'chat-bubble user-bubble owui-user-bubble' },
      t.context_question ? el('div', { class: 'chat-quote-ref' }, `↩ 回应${getButlerDisplayName()}：「${cleanPreview(t.context_question)}」`) : null,
      el('p', { class: 'chat-p' }, userText, userMeta),
      owuiIcon('tailRight', 'tg-tail-wrap is-right'));
    attachBubbleDoubleTapReaction(userBubble);
    const userMsg = el('div', { class: 'chat-msg user owui-user-group' },
      userBubble,
      el('div', { class: 'owui-user-actions tg-hover-actions' },
        jobBadge ? el('span', { class: 'chat-job-tag' }, jobBadge) : null,
        t.started_at ? el('span', { class: 'num' }, clock(t.started_at)) : null,
        el('button', { type: 'button', class: 'owui-icon-btn', title: '重新编辑并发送', 'aria-label': '编辑消息', onclick: () => { input.value = userText; input.focus(); } }, owuiIcon('editPencil')),
        el('button', { type: 'button', class: 'owui-icon-btn', title: '复制这条消息', 'aria-label': '复制消息', onclick: (e) => copyWithFeedback(e.currentTarget, userText) }, owuiIcon('copy'))));
    const hasItems = Array.isArray(t.items) && t.items.length > 0;
    const answerText = t.answer || (hasItems ? `已为你整理 ${t.items.length} 项记录与建议：` : '已处理完成。');
    const bodyHost = el('div', { class: 'chat-body-host' },
      t.status === 'failed' ? el('p', { class: 'error' }, `这一轮没跑通：${t.error || '原因不明'}`)
        : t.status === 'cancelled' ? stopSummary(t, userText)
          : t.status === 'running' ? el('div', { class: 'nijika-live-head tg-live-typing-row' },
            el('span', { class: 'tg-typing-dots', 'aria-hidden': 'true' }, el('i'), el('i'), el('i')),
            el('span', { class: 'tg-typing-label meta' }, '正在输入…'))
            : renderChatBody(answerText),
      t.status === 'done' ? renderReplyDetail(t.detail) : null);
    const cutHist = cutNotice(t);
    if (cutHist) bodyHost.append(cutHist);
    const assistantMeta = el('span', { class: 'tg-msg-meta is-assistant num' },
      t.steps && t.steps > 1 ? el('span', { class: 'tg-step-count' }, `${t.steps} 步`) : null,
      t.started_at ? el('span', { class: 'tg-msg-time' }, clock(t.started_at)) : null);
    const assistantBubble = el('div', { class: 'chat-bubble assistant-bubble owui-assistant-col' },
      el('div', { class: 'chat-sender-row owui-sender-row' },
        butlerSenderNode(),
        t.model ? el('span', { class: 'chat-model-pill num' }, `${t.model} · ${t.steps || 1} 步`) : null,
        t.started_at ? el('span', { class: 'owui-msg-timestamp num' }, clock(t.started_at)) : null),
      t.status !== 'running' && (t.tool_log || []).length ? renderOwuiStatusHistory(t.tool_log, { isRunning: false }) : null,
      bodyHost,
      renderInlineItems(t.items),
      assistantMeta,
      owuiIcon('tailLeft', 'tg-tail-wrap is-left'),
      el('div', { class: 'chat-footer-acts owui-action-bar tg-hover-actions' },
        el('button', { type: 'button', class: 'owui-icon-btn', title: '复制回复', 'aria-label': '复制回复', onclick: (e) => copyWithFeedback(e.currentTarget, humanizeText(answerText)) }, owuiIcon('copy')),
        el('button', { type: 'button', class: 'owui-icon-btn', title: '只重新解释，不重复执行动作', 'aria-label': '重新解释', onclick: () => { input.value = `请只重新解释下面的问题，不修改记录：${userText}`; go('inspect'); } }, owuiIcon('regenerate')),
        el('button', { type: 'button', class: 'chat-act-btn', title: '接着追问', onclick: () => { thread = t.id; input.placeholder = `接着刚才的话题继续跟${getButlerDisplayName()}聊…`; input.focus(); } }, '↻ 接着追问')));
    attachBubbleDoubleTapReaction(assistantBubble);
    const assistantMsg = el('div', { class: 'chat-msg assistant owui-assistant-group' },
      nijikaAvatarSvg(),
      assistantBubble);
    return [userMsg, assistantMsg];
  };

  // 流顶：有事等你定时只留一行指向「等你定」（2026-11-10 起卡片不在聊天里画）；经典页的资料缺口仍在这里点选回答。
  const renderPendingTop = () => {
    const cur = getActiveThread();
    const shownIds = pendingHost ? new Set() : new Set((cur?.turns || []).flatMap((t) => (t.items || []).map((i) => i.id)));
    const open = pendingItems.filter((i) => i.status === 'open' && !shownIds.has(i.id));
    // butler_items：只留一行指过去。提醒（续费、大额扣费）在今天页，不算进「等你定」的件数
    const real = open.filter((i) => !i.isGap && !(i.kind === '提醒' && (!i.action?.type || i.action.type === 'none')) && !String(i.key || '').startsWith('mail-todo:'));
    const list = open.filter((i) => i.isGap);    // 资料缺口：经典页原来的点选回答
    const ref = real.length ? sayRef(real.length === 1 ? `有 1 件事等你定：${cleanPreview(real[0].title)}` : `有 ${real.length} 件事等你定，最上面是：${cleanPreview(real[0].title)}`) : null;
    if (!list.length) return ref ? el('div', { class: 'chat-pending-top is-ref' }, ref) : null;
    const qs = list.filter((i) => i.action?.type === 'inquire'), others = list.filter((i) => i.action?.type !== 'inquire');
    let openPref = !pendingHost && (typeof window === 'undefined' || window.innerWidth >= 768);
    try {
      const saved = sessionStorage.getItem('nijika-pending-open');
      if (saved === '1') openPref = true;
      else if (saved === '0') openPref = false;
    } catch { /* ignore */ }
    const box = el('details', { class: 'chat-pending-top', open: openPref || undefined },
      el('summary', { onclick: () => requestAnimationFrame(() => { try { sessionStorage.setItem('nijika-pending-open', box.open ? '1' : '0'); } catch { /* ignore */ } }) }, hkIcon('chat', 'q-chip-ico'), ` 待你回复 ${list.length}`, qs.length ? el('small', { class: 'meta' }, `（${qs.length} 个问题${others.length ? `，${others.length} 条建议` : ''}）`) : null),
      el('p', { class: 'meta chat-pending-hint' }, `点一个选项，或直接在${pendingHost ? '上方' : '下方'}输入框用自己的话回，${getButlerDisplayName()}会接着处理。`),
      renderInlineItems([...qs, ...others], { compact: false }));
    if (!ref) return box;
    box.className = 'chat-pending-gaps';
    return el('div', { class: 'chat-pending-top is-ref' }, ref, box);
  };

  const syncPendingTop = () => {
    const topNew = renderPendingTop();
    if (pendingHost) {
      pendingHost.hidden = !topNew;
      pendingHost.replaceChildren(...(topNew ? [topNew] : []));
      return;
    }
    const topNow = streamEl.querySelector('.chat-pending-top');
    if (topNow) { if (topNew) topNow.replaceWith(topNew); else topNow.remove(); } else if (topNew) streamEl.prepend(topNew);
  };

  const renderStream = () => {
    visibleItems.clear();
    rememberItems(pendingItems);
    streamEl.replaceChildren();
    if (pendingHost) {
      syncPendingTop();
    } else {
      const top = renderPendingTop();
      if (top) streamEl.append(top);
    }
    const cur = getActiveThread();
    if (!cur || !cur.turns.length) {
      const stage = emptyStage ? emptyStage() : null;
      streamEl.append(stage || el('div', { class: 'chat-msg assistant owui-assistant-group' },
        nijikaAvatarSvg(),
        el('div', { class: 'chat-bubble assistant-bubble owui-assistant-col' },
          el('div', { class: 'chat-sender-row owui-sender-row' }, butlerSenderNode(), el('span', { class: 'chat-model-pill' }, '在线陪伴中')),
          el('p', { class: 'chat-p' }, '今天想聊什么？也可以让我先看看有哪些事情需要处理。'))));
    } else {
      for (const t of cur.turns) streamEl.append(...renderTurnNodes(t));
    }
    markLatest();
  };

  const switchThread = (newRootId) => {
    if (running) { toast('这一轮还在处理中，请先等它完成或停下'); return; }
    activeRootId = newRootId;
    const cur = getActiveThread();
    thread = cur ? cur.lastId : null;
    try { sessionStorage.setItem('nijika-active-thread', newRootId == null ? 'new' : String(newRootId)); } catch { /* ignore */ }
    renderStream();
    if (onThreadsChange) onThreadsChange(threads, activeRootId);
  };

  // ---- 发送 / 停下 ----
  const sendStopBtn = el('button', {
    type: 'button',
    class: 'owui-send-btn pill-send-btn',
    'aria-label': `发送给${skin.name()}`,
    title: '发送（Enter）',
    onclick: async (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (activeRunId) {
        sendStopBtn.disabled = true;
        try { await post(`/api/butler/runs/${activeRunId}/cancel`); toast(`已通知${skin.name()}停下当前轮次`); }
        catch (err) { toast(err.message, 'error'); }
        finally { sendStopBtn.disabled = false; }
      } else {
        go();
      }
    }
  }, owuiIcon('sendArrow'));
  const setGeneratingState = (on, runId = null) => {
    activeRunId = on ? runId : null;
    running = on;
    sendStopBtn.type = 'button';
    sendStopBtn.className = (on ? 'owui-stop-btn' : 'owui-send-btn') + ' pill-send-btn';
    sendStopBtn.title = on ? '停下当前生成（Esc）' : '发送（Enter）';
    sendStopBtn.setAttribute('aria-label', on ? '停下当前生成' : `发送给${skin.name()}`);
    sendStopBtn.replaceChildren(owuiIcon(on ? 'stopSquare' : 'sendArrow'));
    skin.setCompanionState(on ? 'thinking' : 'idle');
    if (opts.onRunningChange) opts.onRunningChange(on);
    window.dispatchEvent(new CustomEvent('hk-agent-run', { detail: { running: on } }));   // 音乐会话据此加快心跳，管家点歌秒级生效
  };

  const runLiveChatTurn = async ({ displayUserText, quoteTitle = '', startRequest, job = 'ask' }) => {
    lastUserInputText = displayUserText;
    setGeneratingState(true, null);
    const stage = streamEl.querySelector('.owui-placeholder-stage, .chat-empty-stage');
    if (stage) stage.remove();
    const nowClock = clock(new Date().toISOString());
    const userMeta = el('span', { class: 'tg-msg-meta is-user num' },
      job !== 'ask' ? el('span', { class: 'tg-job-chip' }, JOB_BADGE[job] || job) : null,
      el('span', { class: 'tg-msg-time' }, nowClock),
      owuiIcon('doubleCheck', 'tg-checks'));
    const userBubble = el('div', { class: 'chat-bubble user-bubble owui-user-bubble' },
      quoteTitle ? el('div', { class: 'chat-quote-ref' }, `↩ 回应${skin.name()}：「${quoteTitle}」`) : null,
      el('p', { class: 'chat-p' }, displayUserText, userMeta),
      owuiIcon('tailRight', 'tg-tail-wrap is-right'));
    attachBubbleDoubleTapReaction(userBubble);
    const userMsg = el('div', { class: 'chat-msg user owui-user-group tg-msg-enter-user' },
      userBubble,
      el('div', { class: 'owui-user-actions tg-hover-actions' }, job !== 'ask' ? el('span', { class: 'chat-job-tag' }, JOB_BADGE[job] || job) : null, el('span', {}, '刚刚')));
    const typingDots = el('span', { class: 'tg-typing-dots', 'aria-hidden': 'true' }, el('i'), el('i'), el('i'));
    const typingLabel = el('span', { class: 'tg-typing-label meta' }, job === 'ask' ? '正在输入…' : `${ jobWaitText(job) }…`);
    const typingRow = el('div', { class: 'nijika-live-head tg-live-typing-row' }, typingDots, typingLabel);
    const livePartialTextNode = document.createTextNode('');
    const livePartialCursor = el('span', { class: 'owui-streaming-cursor', 'aria-hidden': 'true' });
    const livePartialP = el('p', { class: 'chat-p' }, livePartialTextNode, livePartialCursor);
    const livePartialBox = el('div', { class: 'chat-md nijika-live-partial', hidden: true }, livePartialP);
    const bodyHost = el('div', { class: 'chat-body-host' },
      el('div', { class: 'nijika-live-box tg-live-box' },
        el('div', { class: 'nijika-live-content' }, typingRow, livePartialBox)));
    const senderRow = el('div', { class: 'chat-sender-row owui-sender-row' }, butlerSenderNode(), el('span', { class: 'chat-model-pill num' }, '思考与调用工具中…'));
    const activeFocusAtSend = getActiveFocusContext();
    const initialStatus = activeFocusAtSend?.title
      ? `已对准「${cleanPreview(activeFocusAtSend.title).slice(0, 22)}」，正在理解你的意思…`
      : (job === 'ask' ? `${skin.name()}收到，正在思考…` : `${jobWaitText(job)}…`);
    const liveStatusNode = renderOwuiStatusHistory([], { isRunning: true, statusText: initialStatus });
    const liveItemsHost = el('div', { class: 'nijika-live-items-slot' });
    const modelPill = el('span', { class: 'chat-model-pill num tabular-nums' }, '思考中 · 0s');
    senderRow.replaceChildren(butlerSenderNode(), modelPill);
    const bubbleInner = el('div', { class: 'chat-bubble assistant-bubble owui-assistant-col' },
      senderRow, liveStatusNode, bodyHost, liveItemsHost, owuiIcon('tailLeft', 'tg-tail-wrap is-left'));
    attachBubbleDoubleTapReaction(bubbleInner);
    const assistantMsg = el('div', { class: 'chat-msg assistant owui-assistant-group is-streaming tg-msg-enter-assistant' }, nijikaAvatarSvg(), bubbleInner);
    streamEl.append(userMsg, assistantMsg);
    markLatest();
    scrollToLatest(true);
    const tStart = Date.now();
    const elapsedTimer = setInterval(() => {
      const sec = Math.max(0, Math.round((Date.now() - tStart) / 1000));
      if (modelPill.isConnected) modelPill.textContent = `${modelPill.dataset.phase || '思考中'} · ${sec}s`;
    }, 1000);
    let seenLiveItemCount = 0;
    let startedRun = null;
    let streamTarget = '';
    let streamShown = '';
    let streamRaf = 0;
    const stepTypewriter = () => {
      streamRaf = 0;
      if (streamShown.length < streamTarget.length) {
        const diff = streamTarget.length - streamShown.length;
        const step = Math.max(1, Math.min(diff, Math.ceil(diff * 0.28)));
        streamShown = streamTarget.slice(0, streamShown.length + step);
        livePartialTextNode.nodeValue = streamShown;
        scrollToLatest(false);
        if (streamShown.length < streamTarget.length) {
          streamRaf = requestAnimationFrame(stepTypewriter);
        }
      }
    };
    const pushStreamTarget = (nextText) => {
      if (!nextText) return;
      streamTarget = nextText;
      typingRow.hidden = true;
      livePartialBox.hidden = false;
      assistantMsg.classList.add('has-partial-stream');
      if (!streamRaf) streamRaf = requestAnimationFrame(stepTypewriter);
    };
    try {
      const { run } = await startRequest();
      startedRun = run;
      if (!run) { assistantMsg.classList.remove('is-streaming'); bodyHost.replaceChildren(el('p', { class: 'chat-p' }, '回答已收到，后续处理尚未启动。')); return null; }
      setGeneratingState(true, run);
      let lastSfxTick = -2;
      const r = await waitRun(run, (tick, liveRun) => {
        const lv = liveRun?.live;
        const liveTools = Array.isArray(liveRun?.tool_log) ? liveRun.tool_log : [];
        if (lv?.phase === 'tool' && lv?.active_tool) {
          const tool = lv.active_tool;
          const v = skin.classifyTool(
            (typeof tool === 'string' ? tool : (tool?.name || tool?.tool || '')),
            (typeof tool === 'object' ? (tool?.label || '') : ''),
          );
          const writing = (v.kind || v.verb) === 'write';
          skin.setCompanionState(writing ? 'writing' : 'reading');
          if (tick - lastSfxTick >= 2) {
            lastSfxTick = tick;
            skin.sfx(v.sfx || (writing ? 'pen.write' : 'paper.rustle'));
          }
          const toolLabel = typeof tool === 'string' ? tool : (tool?.label || tool?.name || v.verb || '处理');
          typingLabel.textContent = `${v.icon} 正在${toolLabel}…`;
          modelPill.dataset.phase = `正在${toolLabel}`;
        } else {
          skin.setCompanionState('thinking');
          typingLabel.textContent = job === 'ask' ? '正在输入…' : `${jobWaitText(job)}…`;
          modelPill.dataset.phase = lv?.partial_text ? '正在组织回复' : (liveTools.length ? `调用工具第 ${liveTools.length} 步` : '思考中');
        }
        if (lv?.partial_text) {
          pushStreamTarget(lv.partial_text);
          modelPill.dataset.phase = '正在回复';
        }
        let statusText = initialStatus;
        if (lv?.phase === 'tool' && lv?.active_tool) {
          statusText = `正在${lv.active_tool.label || lv.active_tool.name || '处理记录'}…`;
        } else if (lv?.partial_text) {
          statusText = '正在回复…';
        } else if (liveTools.length) {
          statusText = `已完成 ${liveTools.length} 步操作，正在整理回复…`;
        }
        liveStatusNode?.updateLive({ statusText, toolLog: liveTools, done: false });
        if (Array.isArray(liveRun?.items) && liveRun.items.length > 0) {
          liveItemsHost.replaceChildren(renderInlineItems(liveRun.items));
          if (liveRun.items.length > seenLiveItemCount) {
            seenLiveItemCount = liveRun.items.length;
            if (onChange) onChange();
          }
        }
      });
      if (streamRaf) { cancelAnimationFrame(streamRaf); streamRaf = 0; }
      assistantMsg.classList.remove('is-streaming');
      if (r.status === 'cancelled') {
        senderRow.replaceChildren(butlerSenderNode(), el('span', { class: 'chat-model-pill' }, '已停下'));
        liveStatusNode?.remove();
        liveItemsHost?.remove();
        bodyHost.replaceChildren(stopSummary(r, displayUserText));
        if ((r.items || []).length) bodyHost.append(renderInlineItems(r.items));
        return r;
      }
      if (r.status !== 'done') { const err = new Error(`未完成：${r.error || '原因不明'}`); err.run = r; throw err; }   // 结果已知：明确失败
      thread = r.id;
      try { if (!activeRootId) activeRootId = r.id; sessionStorage.setItem('nijika-active-thread', String(activeRootId)); } catch { /* ignore */ }
      senderRow.replaceChildren(butlerSenderNode(), r.model ? el('span', { class: 'chat-model-pill num' }, `${r.model} · ${r.steps || 1} 步`) : '');
      const hasLiveItems = Array.isArray(r.items) && r.items.length > 0;
      const finalAnswer = r.answer || (hasLiveItems ? `已为你整理 ${r.items.length} 项记录与建议：` : '已处理完成。');
      const cleanedFinal = humanizeText(finalAnswer || '').trim();
      if (cleanedFinal && streamShown.length < cleanedFinal.length) {
        typingRow.hidden = true;
        livePartialBox.hidden = false;
        assistantMsg.classList.add('has-partial-stream');
        const remain = cleanedFinal.slice(streamShown.length);
        const frames = Math.min(14, Math.max(4, Math.ceil(remain.length / 8)));
        const chunkLen = Math.max(1, Math.ceil(remain.length / frames));
        for (let pos = streamShown.length; pos < cleanedFinal.length; pos += chunkLen) {
          livePartialTextNode.nodeValue = cleanedFinal.slice(0, Math.min(cleanedFinal.length, pos + chunkLen));
          scrollToLatest(false);
          await new Promise((res) => setTimeout(res, 16));
        }
      }
      liveItemsHost.replaceChildren();
      if ((r.tool_log || []).length) {
        liveStatusNode?.updateLive({ toolLog: r.tool_log, done: true });
      } else {
        liveStatusNode?.remove();
      }
      bodyHost.replaceChildren(renderChatBody(finalAnswer), renderReplyDetail(r.detail));
      const cut = cutNotice(r);
      if (cut) bodyHost.append(cut);
      reconcileItems(r.items);
      for (const i of r.items || []) for (const node of streamEl.querySelectorAll(`[data-item-id="${i.id}"]`)) node.replaceWith(renderInlineItems([i]));
      syncPendingTop();
      if (hasLiveItems) {
        const deckEl = document.querySelector('.os-stacked-deck, .os-tea-deck-section');
        if (deckEl) animateTicketEject(assistantMsg, deckEl, r.items.length);
      }
      const cur = getActiveThread();
      if (cur) { cur.turns.push(r); cur.lastId = r.id; } else threads.unshift({ rootId: activeRootId, lastId: r.id, title: cleanPreview(displayUserText).slice(0, 26) || `与${getButlerDisplayName()}的对话`, turns: [r], updatedAt: r.started_at });
      if (onThreadsChange) onThreadsChange(threads, activeRootId);
      const inlineNode = renderInlineItems(r.items);
      if (inlineNode) bubbleInner.append(inlineNode);
      const doneMeta = el('span', { class: 'tg-msg-meta is-assistant num' },
        r.steps && r.steps > 1 ? el('span', { class: 'tg-step-count' }, `${r.steps} 步`) : null,
        el('span', { class: 'tg-msg-time' }, r.started_at ? clock(r.started_at) : nowClock));
      bubbleInner.append(doneMeta);
      const footer = el('div', { class: 'chat-footer-acts owui-action-bar tg-hover-actions' },
        el('button', { type: 'button', class: 'owui-icon-btn', title: '复制回复', onclick: (e) => copyWithFeedback(e.currentTarget, humanizeText(finalAnswer)) }, owuiIcon('copy')),
        el('button', { type: 'button', class: 'owui-icon-btn', title: '重新解释，不重复执行动作', onclick: () => { input.value = `请只重新解释下面的问题，不修改记录：${displayUserText}`; go('inspect'); } }, owuiIcon('regenerate')),
        el('button', { type: 'button', class: 'chat-act-btn', onclick: () => { thread = r.id; input.focus(); } }, '↻ 继续追问'));
      if ((r.items || []).length && onChange) footer.append(el('button', { type: 'button', class: 'chat-act-btn primary', onclick: () => onChange() }, '✓ 刷新页面看板'));
      bubbleInner.append(footer);
      scrollToLatest(true);
      return r;
    } catch (e) {
      if (streamRaf) { cancelAnimationFrame(streamRaf); streamRaf = 0; }
      assistantMsg.classList.remove('is-streaming');
      liveStatusNode?.remove();
      liveItemsHost?.remove();
      if (e.run) {
        // 服务端明确说没办成：说清原因、失败前办了什么，给「重新发送」（2026-11-09：原来一律写「结果尚未确认、别重复提交」，
        // 和上面的失败原因互相矛盾；输入框也被清空，要重发只能重打）
        const fr = e.run;
        const doneItems = (fr.items || []).filter((i) => i.mode === 'done' && i.status !== 'undone');
        senderRow.replaceChildren(butlerSenderNode(), el('span', { class: 'chat-model-pill' }, '没办成'));
        bodyHost.replaceChildren(
          el('p', { class: 'error' }, `这一轮没办成：${fr.error || '原因不明'}`),
          el('p', { class: 'meta' }, doneItems.length ? `失败前已经办好 ${doneItems.length} 件（见下方，能撤销），重发前看一眼，免得重复。` : '没有改动任何记录，可以放心重发。'),
          job === 'ask' ? el('button', { type: 'button', class: 'chat-more-btn', onclick: () => runPrompt(displayUserText, 'ask') }, '重新发送') : '');
        if ((fr.items || []).length) bodyHost.append(renderInlineItems(fr.items));
        toast('这一轮没办成', 'error');
        return null;
      }
      bodyHost.replaceChildren(el('p', { class: 'error' }, e.message));
      if (!startedRun && !input.value.trim()) input.value = displayUserText;
      if (startedRun) bodyHost.append(el('p', { class: 'meta' }, '连接断了，这一轮的结果还不确定。等一会儿刷新看看，先别重复提交。'));
      toast(e.message, 'error');
      return null;
    } finally {
      clearInterval(elapsedTimer);
      setGeneratingState(false, null);
    }
  };

  // ---- 附件 ----
  let pendingAttachments = [];
  let uploading = false;
  const attachmentTray = el('div', { class: 'chat-attachments', 'aria-live': 'polite' });
  const paintAttachments = () => {
    attachmentTray.replaceChildren(...pendingAttachments.map((a) => el('details', { class: 'chat-attachment' },
      el('summary', {}, `${a.name} · ${a.method} · ${a.chars} 字`),
      el('pre', { style: 'white-space:pre-wrap;max-height:180px;overflow:auto' }, a.preview),
      el('button', { type: 'button', class: 'btn quiet sm', onclick: () => { pendingAttachments = pendingAttachments.filter((x) => x.id !== a.id); paintAttachments(); } }, '移除附件'))));
  };
  const fileInput = el('input', { type: 'file', accept: '.pdf,.docx,.txt,.md,.csv,.png,.jpg,.jpeg,.webp', multiple: true, hidden: true, 'aria-label': '上传文档或图片' });
  fileInput.addEventListener('change', async () => {
    if (uploading || running) return;
    const files = [...fileInput.files]; fileInput.value = '';
    if (files.length + pendingAttachments.length > 4) { toast('每轮最多 4 个附件'); return; }
    uploading = true;
    for (const file of files) {
      const status = el('p', { class: 'meta' }, `正在识别 ${file.name}…`); attachmentTray.append(status);
      try {
        if (file.size > 10 * 1024 * 1024) throw new Error('每个附件不能超过 10 MB');
        pendingAttachments.push(await api(`/api/butler/attachments?name=${encodeURIComponent(file.name)}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file }));
        paintAttachments();
      } catch (e) { status.className = 'error'; status.textContent = `${file.name}：${e.message}`; }
    }
    uploading = false;
  });

  // ---- 发起一轮 ----
  const startRun = (body) => {
    const briefParam = new URLSearchParams((location.hash || '').split('?')[1] || '').get('brief');
    const briefId = briefParam && /^\d+$/.test(briefParam) ? Number(briefParam) : undefined;
    const activeFocus = body.focus_context !== undefined ? body.focus_context : getActiveFocusContext();
    return post('/api/butler/run', {
      music_session: sessionStorage.getItem('hk.music.session'),
      ...(sessionStorage.getItem('hk.space.session') ? {
        space_session: sessionStorage.getItem('hk.space.session'),
        space_surface: sessionStorage.getItem('hk.space.surface') || '',
      } : {}),
      thread: THREADED_JOBS.includes(body.job) ? thread : null,
      visible_items: [...visibleItems.values()],
      ...(briefId ? { brief_id: briefId } : {}),
      ...(activeFocus ? { focus_context: activeFocus } : {}),
      ...body,
    });
  };

  const go = async (forcedJob = null, forceDepth = null) => {
    if (running) return;
    const job = forcedJob || (intakeMode ? 'intake' : 'ask');
    const rawText = input.value.trim();
    if (uploading) { toast('附件仍在识别，请稍候'); return; }
    if (!rawText && !pendingAttachments.length && !['mentor', 'organize', 'backfill'].includes(job)) { input.focus(); return; }
    const attached = pendingAttachments.slice();
    const target = replyTarget;
    const requestText = (target && target.isGap && rawText)
      ? `你刚才主动向我确认（${target.area || '日常'}）：「${target.title}」。\n我的回答是：「${rawText}」。\n请按我的回答把对应信息整理归档。`
      : (target && target.context && rawText)
        ? `${target.context}\n我说：「${rawText}」`
        : (rawText || (attached.length ? '请阅读附件，概括要点和需要确认的内容。' : ''));
    const displayUserText = (rawText || (attached.length ? requestText : jobDisplayText(job) || job)) + (attached.length ? '\n附件：' + attached.map((a) => a.name).join('、') : '');
    const useDepth = forceDepth || (job === 'ask' ? depthMode : 'auto');
    input.value = '';
    input.style.height = '';
    composerPod.classList.remove('has-text');
    setReplyTarget(null);
    topExtraSlot.hidden = true;
    if (target && target.isGap && rawText) {
      const gapItem = pendingItems.find((x) => x.id === target.id);
      if (gapItem) gapItem.status = 'accepted';
      syncPendingTop();
      if (onItemsChange) onItemsChange(pendingItems);
    }
    const body = target && target.id && !target.isGap && rawText && !attached.length
      ? { job: 'ask', intent: { kind: 'suggest_decide', item_id: target.id, answer: rawText }, depth: useDepth }   // 回答某个问题：走意图，服务端把那条带进上下文
      : { job, text: requestText, attachments: attached.map((a) => a.id), depth: useDepth };
    await runLiveChatTurn({ displayUserText, quoteTitle: target ? target.title : '', job, startRequest: async () => { const s = await startRun(body); pendingAttachments = []; paintAttachments(); return s; } });
  };

  const runPrompt = (text, job = 'ask', depth = 'auto') => { input.value = text; input.focus(); if (job) go(job, depth); };
  // 外部发起一轮（Spotlight、查证按钮）：text 交给模型，display 是对话流里显示的那句；返回这一轮的结果
  const runText = (text, { job = 'ask', display = '', depth = null } = {}) => {
    if (running) { toast('这一轮还在处理中'); return Promise.resolve(null); }
    setReplyTarget(null);
    const useDepth = depth || (job === 'ask' ? depthMode : 'auto');
    const shown = display || text || jobDisplayText(job) || job;
    return runLiveChatTurn({ displayUserText: shown, job, startRequest: () => startRun({ job, text: text || '', depth: useDepth }) });
  };
  // 别处已经启动的一轮（在「等你定」点了回答，服务器存好以后她接着办）：接到对话流里实时看，不重新提交
  const followRun = (run, { display = '', quoteTitle = '' } = {}) => {
    if (running || !run) return Promise.resolve(null);
    return runLiveChatTurn({ displayUserText: display, quoteTitle, job: 'ask', startRequest: async () => ({ run }) });
  };
  // 待定事项由外壳统一拉取时，同步一份进来，发问时带上「用户眼前有哪些事项」
  const setPendingItems = (list) => {
    pendingItems = (Array.isArray(list) ? list : []).filter((i) => i.status === 'open');
    visibleItems.clear();
    rememberItems(pendingItems);
    for (const t of getActiveThread()?.turns || []) rememberItems(t.items || []);
    syncPendingTop();
  };
  const runIntent = (intent, { display = '', quoteTitle = '', job = 'ask', depth = null } = {}) => {
    if (running) { toast('这一轮还在处理中'); return; }
    setReplyTarget(null);
    const useDepth = depth || (job === 'ask' ? depthMode : 'auto');
    return runLiveChatTurn({ displayUserText: display || '替我处理这件事', quoteTitle, job, startRequest: () => startRun({ job, intent, depth: useDepth }) });
  };

  // ---- 深想 / 随手记 / + 菜单 / 键盘 ----
  const modeHintSpan = el('span', { class: 'owui-mode-hint' }, `${getButlerDisplayName()} · 自动`);
  const cleanDuplicatePills = () => {
    const parent = composerPod.parentElement;
    if (!parent) return;
    const existing = parent.querySelectorAll('.os-chat-quick-pills .os-chat-pill');
    for (const pill of existing) {
      if (pill.textContent.includes('随手记')) pill.remove();
    }
  };

  const syncModeUI = () => {
    const isDeep = depthMode === 'deep';
    const bName = getButlerDisplayName();
    // 开关状态用 aria-pressed 和填充色表达，不在文字后面拼「×」；图标用统一线宽的 SVG，不用 ✦ ✎ 这类字符（2026-11-09）
    depthPillBtn.classList.toggle('is-active', isDeep);
    depthPillBtn.setAttribute('aria-pressed', String(isDeep));
    intakePillBtn.classList.toggle('is-active', intakeMode);
    intakePillBtn.setAttribute('aria-pressed', String(intakeMode));
    modeHintSpan.textContent = intakeMode ? `${bName} · 随手记` : isDeep ? `${bName} · 深度思考` : `${bName} · 自动`;
    if (!replyTarget) input.placeholder = defaultPlaceholder();
    cleanDuplicatePills();
  };
  const depthPillBtn = el('button', { type: 'button', class: 'owui-cap-pill', 'aria-pressed': 'false', title: '切换思考深度（自动 / 深度思考）', onclick: () => { depthMode = depthMode === 'auto' ? 'deep' : 'auto'; syncModeUI(); } }, icon('sparkles'), el('span', {}, '深想'));
  const intakePillBtn = el('button', { type: 'button', class: 'owui-cap-pill', 'aria-pressed': 'false', title: '切换随手记模式（开启后直接归档）', onclick: () => { intakeMode = !intakeMode; syncModeUI(); } }, icon('pencil'), el('span', {}, '随手记'));

  const plusMenu = el('div', { class: 'owui-plus-menu', hidden: true });
  const plusBtn = el('button', { type: 'button', class: 'owui-plus-btn', title: `展开${skin.name()}快捷动作菜单`, 'aria-label': `展开${skin.name()}快捷动作菜单`, 'aria-expanded': 'false', onclick: (e) => {
    e.stopPropagation();
    const open = plusMenu.hidden;
    plusMenu.hidden = !open;
    plusBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  } }, owuiIcon('plusAlt'));
  const closePlus = () => { plusMenu.hidden = true; plusBtn.setAttribute('aria-expanded', 'false'); };
  const plusItem = (icon, label, sub, fn) => el('button', { type: 'button', class: 'owui-plus-item', onclick: () => { closePlus(); fn(); } }, hkIcon(icon, 'q-chip-ico'), el('span', {}, label), sub ? el('small', {}, sub) : null);
  plusMenu.append(
    el('button', { type: 'button', class: 'owui-plus-item', onclick: () => { closePlus(); fileInput.click(); } }, '上传文档或图片'),
    plusItem('sparkle', '切换深度思考模式', '开启/关闭深想', () => { depthMode = depthMode === 'auto' ? 'deep' : 'auto'; syncModeUI(); }),
    plusItem('pen', '切换随手记模式', '一句话直接归档', () => { intakeMode = !intakeMode; syncModeUI(); }),
    plusItem('sparkle', '主动整理桌面', '巡检与补缺', () => go('organize', 'deep')),
    plusItem('target', '理清当前思绪', '核对主线', () => go('mentor', 'deep')),
    plusItem('note', '从年轮回填档案', '补齐人脉经历', () => go('backfill', 'deep')));
  const plusWrap = el('div', { class: 'owui-plus-wrap' }, plusBtn, plusMenu);
  const onDocClick = (e) => { if (!plusMenu.hidden && !plusWrap.contains(e.target)) closePlus(); };
  document.addEventListener('click', onDocClick);
  disposers.push(() => document.removeEventListener('click', onDocClick));

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      go();
    } else if (e.key === 'ArrowUp' && !input.value && lastUserInputText) {
      e.preventDefault();
      input.value = lastUserInputText;
      input.setSelectionRange(input.value.length, input.value.length);
    } else if (e.key === 'Escape') {
      if (activeRunId) sendStopBtn.click();
      else if (replyTarget) setReplyTarget(null);
      else if (!topExtraSlot.hidden) topExtraSlot.hidden = true;
    }
  });

  input.addEventListener('input', () => {
    const has = Boolean(input.value.trim());
    composerPod.classList.toggle('has-text', has);
    input.style.height = 'auto';
    input.style.height = has ? `${Math.min(input.scrollHeight, 112)}px` : '';
  });

  const composerLeft = el('div', { class: 'owui-composer-left' }, plusWrap, el('span', { class: 'owui-v-divider', 'aria-hidden': 'true' }), depthPillBtn, intakePillBtn, ...(opts.extraLeft || []));
  const composerRight = el('div', { class: 'owui-composer-right pill-actions' }, ...(opts.extraRight || []), modeHintSpan, sendStopBtn);
  const composerMainRow = el('div', { class: 'tg-composer-main-row' },
    composerLeft,
    el('div', { class: 'owui-composer-input-row tg-composer-input-row' }, hkIcon('pen', 'pill-edit-ico'), input),
    composerRight);
  const composerPod = el('div', { class: 'nijika-input-pill owui-composer-pod tg-composer-pod' },
    composerTopSlot, fileInput, attachmentTray, composerMainRow);

  // 刷新时还在跑的轮次：继续观察，绝不重新提交
  const resumeRunning = () => {
    for (const th of threads) for (const turn of th.turns.filter((t) => t.status === 'running')) {
      waitRun(turn.id).then((result) => {
        if (!streamEl.isConnected) return;
        Object.assign(turn, result);
        reconcileItems(result.items);
        renderStream();
      }).catch((error) => { if (streamEl.isConnected) toast(`执行结果尚未确认：${error.message}`, 'error'); });
    }
  };

  renderStream();
  resumeRunning();
  setTimeout(cleanDuplicatePills, 0);
  setTimeout(cleanDuplicatePills, 300);

  return {
    input, streamEl, composerPod, composerTopSlot, focusPill, topExtraSlot, composerLeft, composerRight,
    go, runPrompt, runIntent, runText, followRun, getThreadId: () => thread, setPendingItems, switchThread, setReplyTarget,
    setFocusContext, getActiveFocusContext,
    renderStream, renderInlineItems, scrollToLatest,
    getThreads: () => threads, getActiveRootId: () => activeRootId, getActiveThread, getPendingItems: () => pendingItems,
    isRunning: () => running, hasRunningTurn: () => threads.some((th) => th.turns.some((t) => t.status === 'running')),
    setIntakeMode: (on) => { intakeMode = Boolean(on); syncModeUI(); }, syncModeUI, cleanDuplicatePills,
    dispose: () => { for (const d of disposers) d(); },
  };
}

