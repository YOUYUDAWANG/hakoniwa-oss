// 对话消息渲染、动作描述与流式运行等待辅助（供 space/omni-converse.js、decide-sheet.js、say-card.js 复用）
import { el, api, humanizeText } from '../lib.js';
import { marked } from '../vendor/marked.esm.js';
import DOMPurify from '../vendor/purify.es.js';
import { openImageViewer } from '../image-viewer.js';
import { attachmentHref } from '../space/converse-core.js';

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

// 她回复里的图（2026-11-15，需求：「我说的发图是它没法发图给我」）：只显示箱庭自己的两种地址——她画过的图、
// 和云端替她存下的图。别的 <img> 不留：外链图片一加载，对方服务器就知道他什么时候在看、从哪个地址来。
// 要在放进页面之前挑：<img> 一进当前文档的 innerHTML 浏览器就开始取图，所以先在 DOMParser 的文档里处理（那里不会发请求）。
// 外链改成一条可点的链接；其余的（data:、没改写干净的本机路径）直接去掉。点图在新标签页看原图。
const OWN_IMAGE = /^\/api\/(?:nijika\/drawings\/\d+\/image|atelier\/images\/\d+\/image|gallery\/media\/\d+\/(?:image|thumb)|chat\/files\/[\w-]+)$/;
const OWN_HOST_RE = 'https?:\\/\\/(?:alife|hakoniwa)\\.example\\.com';
const OWN_DIRECT_IMG_PATH = '\\/api\\/(?:nijika\\/drawings\\/\\d+\\/image|atelier\\/images\\/\\d+\\/image|gallery\\/media\\/\\d+\\/(?:image|thumb))';

function normalizeOwnMediaMarkdown(text) {
  if (!text || !text.includes('/api/')) return text;
  const codeRe = /```[\s\S]*?```|`[^`\n]+`/g;
  const fixSeg = (seg) => {
    if (!seg.includes('/api/')) return seg;
    let out = seg.replace(
      new RegExp(`!\\[([^\\]\\n]*)\\]\\(\\s*(?:${OWN_HOST_RE})(\\/api\\/(?:nijika\\/drawings\\/\\d+\\/image|atelier\\/images\\/\\d+\\/image|gallery\\/media\\/\\d+\\/(?:image|thumb)|chat\\/files\\/[\\w-]+))\\s*\\)`, 'gi'),
      '![$1]($2)',
    );
    out = out.replace(
      new RegExp(`(?<!!)\\[([^\\]\\n]*)\\]\\(\\s*(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})\\s*\\)`, 'gi'),
      '![$1]($2)',
    );
    const stash = [];
    out = out.replace(/!?\[[^\]\n]*\]\([^)\n]*\)/g, (m) => { stash.push(m); return `\x00M${stash.length - 1}\x00`; });
    out = out.replace(
      new RegExp(`<(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})>|(?<![(\\[<\`"A-Za-z0-9_/:.-])(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})(?![A-Za-z0-9_/-])|(?<![(\\[<\`"A-Za-z0-9_/:.-])(?:${OWN_HOST_RE})(\\/api\\/chat\\/files\\/[\\w-]+)(?![A-Za-z0-9_/-])`, 'gi'),
      (_m, p0, p1, p2) => `![](${p0 || p1 || p2})`,
    );
    return out.replace(/\x00M(\d+)\x00/g, (_m, i) => stash[Number(i)]);
  };
  let res = '', last = 0, m;
  while ((m = codeRe.exec(text)) !== null) {
    if (m.index > last) res += fixSeg(text.slice(last, m.index));
    res += m[0];
    last = m.index + m[0].length;
  }
  if (last < text.length) res += fixSeg(text.slice(last));
  return res;
}
function keepOwnImages(html) {
  if (!/<img/i.test(html)) return html;
  const doc = new DOMParser().parseFromString(html, 'text/html');
  for (const img of [...doc.body.querySelectorAll('img')]) {
    const src = img.getAttribute('src') || '';
    const alt = img.getAttribute('alt') || '';
    if (OWN_IMAGE.test(src)) {
      const pic = doc.createElement('img');
      pic.setAttribute('src', attachmentHref(src));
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
  const cleaned = normalizeOwnMediaMarkdown(humanizeText(rawText || '').trim())
    .replace(/\]\(\s*hakoniwa:\/\/(space|creation)\/((?:[^\s()<>"]|\([^\s()<>"]*\))*)\s*\)/g, (_m, kind, rest) => {
      let encoded = String(rest);
      try { encoded = encodeURI(decodeURI(encoded)); } catch { encoded = encodeURI(encoded); }
      return `](#hk-deep:${kind}/${encoded.replace(/\(/g, '%28').replace(/\)/g, '%29')})`;
    });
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
    if (href.startsWith('#hk-deep:')) {
      a.classList.add('ask-deep-pill');
      continue;
    }
    if (!/^(https?:|mailto:|#|\/)/i.test(href)) { a.removeAttribute('href'); continue; }
    a.setAttribute('href', attachmentHref(href));
    a.target = '_blank'; a.rel = 'noopener';
  }
  for (const p of box.querySelectorAll('p')) p.classList.add('chat-p');
  box.addEventListener('click', (e) => {
    const deepA = e.target.closest?.('a.ask-deep-pill');
    if (deepA && !e.metaKey && !e.ctrlKey && !e.shiftKey && !(e.button > 0)) {
      const raw = (deepA.getAttribute('href') || '').slice('#hk-deep:'.length);
      try {
        const u = new URL(`hakoniwa://${raw}`);
        const kind = u.hostname.toLowerCase();
        const seg = u.pathname.replace(/^\/+/, '').split('/')[0] || '';
        if (kind === 'space' && seg) {
          e.preventDefault();
          const qp = u.searchParams;
          const workRaw = qp.get('work_id') || qp.get('workId');
          window.dispatchEvent(new CustomEvent('hakoniwa:open-page', {
            detail: {
              page: seg,
              ...(qp.get('date') ? { date: qp.get('date') } : {}),
              ...(qp.get('slug') ? { slug: qp.get('slug'), id: qp.get('slug') } : {}),
              ...(qp.get('tab') ? { tab: qp.get('tab') } : {}),
              ...(qp.get('track') ? { track: qp.get('track') } : {}),
              ...(qp.get('play') ? { play: qp.get('play') } : {}),
              ...(qp.get('item') ? { item: qp.get('item') } : {}),
              ...(qp.get('bring') ? { bring: qp.get('bring') } : {}),
              ...(qp.get('q') ? { q: qp.get('q') } : {}),
              ...(workRaw && Number(workRaw) > 0 ? { work_id: Number(workRaw) } : {}),
            },
          }));
          return;
        }
      } catch { /* ignore */ }
    }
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
