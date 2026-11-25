// 新空间 · 整页对话（2026-11-15）：只和助手说话，后端是 /api/chat/*（hakoniwa/plain_chat.py）。
// 设计说明：「我感觉我想要能够直接就代替ChatGPT的Chat模式的那种感觉」；最初做成纯模型回答，他当天说「不能再做出来第二个大脑了」，改成每一句都交给助手。
// 当晚他点了「接进导航」：这一页成了顶栏的「整页对话」（#/space/talk）。旧的那一页（talk-view.js）11-16 删掉了（计划阶段 7.1）。
// 页面本体是 React 包 /static/agent-ui/ask.js（源在 frontend/src/ask.tsx）。这里只做几件事：
// 给壳一个页面实例（root、reveal、focus、refresh、dispose）、第一次打开这一页时才把包和样式取回来、把壳的提示条和几个回调递进去、
// 把台面气泡带过来的字和「打开哪一段」转交给页面（页面还没加载完时先记着）。
import { el, toast } from '../lib.js';

// 服务端只给静态的 import … from 这种写法 加版本号，动态 import 和样式要自己带上，不然部署后会拿到旧缓存
const VERSION = new URL(import.meta.url).search || '';
const CSS_HREF = `/static/agent-ui/ask.css${VERSION}`;

// 包只在这里动态取：不能写成文件顶上的静态 import，那样每次开网页都要下载它（chat.js 就是这么拖慢启动的）
let bundle = null;
function loadBundle() {
  bundle ||= import(`../agent-ui/ask.js${VERSION}`).catch((err) => { bundle = null; throw err; });
  return bundle;
}

function loadStyles() {
  let link = document.querySelector('link[data-hk-ask-css]');
  if (link?.sheet) return Promise.resolve();
  const fresh = !link;
  if (fresh) link = el('link', { rel: 'stylesheet', href: CSS_HREF, 'data-hk-ask-css': '1' });
  return new Promise((resolve, reject) => {
    link.addEventListener('load', () => resolve(), { once: true });
    link.addEventListener('error', () => { link.remove(); reject(new Error('样式没取到')); }, { once: true });
    if (fresh) document.head.append(link);
  });
}

// 「她这边」「在看」「常驻」11-16 先在 ?try=her-side、?try=pins 的地址线上验过（AGENTS.md：新界面先放不进导航的地址），已默认打开。
// 气泡从哪一页交过来的（计划阶段 2.6）：台面、整页对话本身不算「别的页面」，不出标签
export function topicOf(state) {
  const focus = state?.focus;
  const scope = state?.scope;
  if (!focus || !scope?.area || scope.area === 'desk' || scope.area === 'talk') return null;
  const label = String(focus.app_label || '').trim();
  const title = String(focus.title || '').trim();
  const text = !title || title === label ? label : (label ? `${label} ${title}` : title);
  return text ? { label: text.slice(0, 40), focus, scope } : null;
}

/**
 * @param onRunFinished 她答完一轮、或他撤销了她做的一件事：壳用它刷新日历、台面、「等你定」
 * @param openCreation  (slug) 在壳的弹层里打开她做的一件作品
 * @param openPage      ({page, date, slug, tab, track, work_id}) 切到她写过的那一页
 * @param openDecide    打开顶栏的「等你定」
 * @param openScreen    切到「助手的屏幕」（右边「她这边」点她的电脑）
 * @param draft         壳的那份对话草稿（conversation-draft.js）：台面气泡点「整页」时，气泡里正在打的字先放在这里
 */
export function createAskView({ onRunFinished = null, openCreation = null, embedCreation = null, openPage = null, openDecide = null, openScreen = null, draft = null } = {}) {
  // onRunFinished(parts?)：答完一轮；parts 里若有 goto，壳可延后打开（说了就能看见）
  const root = el('section', { class: 'sp-ask', 'aria-label': '对话' });
  let app = null;
  let booting = null;
  let disposed = false;
  let wantFocus = false;
  let wantRoot;   // 页面还没加载完时壳就说了要打开哪一段：undefined = 没说，null = 新的一段，数字 = 旧对话的根
  let wantThread; // 推送点进来要打开的那一段（新对话的编号，不是旧对话的根）

  // 气泡带过来的东西交给页面：先打开那一段，再把字放进它的输入框（顺序反了字会落进切走的那一段里）
  async function handOver() {
    if (!app || disposed) return;
    const target = wantRoot;
    wantRoot = undefined;
    const thread = wantThread;
    wantThread = undefined;
    const text = draft?.state.text || '';
    const rawFiles = Array.isArray(draft?.state.files) ? [...draft.state.files] : [];
    const files = rawFiles.length;
    const topic = topicOf(draft?.state);
    if (text || files) draft.update({ text: '', files: [], notes: [] });
    if (topic) draft.update({ focus: null, scope: null });
    // 气泡里是新的一段、又带了字或附件过来：在这边也开一段新的，不让这句话落进别的对话里
    if (typeof thread === 'number') app.openThread(thread);   // 推送、气泡「整页」带过来的那一段（新对话的编号）
    else if (typeof target === 'number') await app.openRoot(target);
    else if (target === null && (text || files)) await app.openRoot(null);
    if (disposed) return;
    if (text) app.setDraft(text);
    if ((text || files || target !== undefined || thread !== undefined) && app.setDraftFiles) app.setDraftFiles(rawFiles);
    if (topic) app.setTopic(topic);   // 输入框上「在看：日历 11-18」：带着它发的那句照旧只围绕这一页答
    if (text || files || target !== undefined || thread !== undefined) setTimeout(() => app?.focus(), 0);
  }

  // 壳在同一下里先切到这一页（reveal）、再说打开哪一段（openRoot）：攒到一起只交一次，
  // 不然字会先落进当前这一段的输入框，紧接着切走就没了
  let handing = false;
  function handOverSoon() {
    if (handing) return;
    handing = true;
    queueMicrotask(() => { handing = false; void handOver(); });
  }

  async function boot() {
    try {
      const [mod] = await Promise.all([loadBundle(), loadStyles()]);
      if (disposed) return;
      root.replaceChildren();
      app = mod.mountAsk(root, {
        toast,
        onRunFinished: (parts) => onRunFinished?.(parts),
        openCreation: (slug) => openCreation?.(slug),
        ...(embedCreation ? { embedCreation: (slug, node) => embedCreation(slug, node) } : {}),
        openPage: (ui) => openPage?.(ui),
        openDecide: () => openDecide?.(),
        openScreen: () => openScreen?.(),
        herSide: true,
        pins: true,
      });
      if (wantFocus) requestAnimationFrame(() => app?.focus());
      await handOver();
    } catch {
      if (disposed) return;
      booting = null;
      // 样式可能也没到：这一句自己带上最少的排版，不指望 ask.css
      root.replaceChildren(el('p', { style: 'margin:auto;font-size:14px;color:rgba(255,248,235,.78);text-shadow:0 1px 3px rgba(0,0,0,.7)' },
        '这一页没加载出来。',
        el('button', {
          type: 'button', style: 'margin-left:12px;padding:0;border:0;background:none;color:#ffe8a3;font:inherit;font-weight:600;cursor:pointer',
          onclick: () => { root.replaceChildren(); booting = boot(); },
        }, '重试')));
    }
  }

  return {
    root,
    // 壳每次切到这一页都会调：第一次才加载，之后只对一下列表和当前对话，再看有没有气泡带过来的字
    reveal() {
      wantFocus = true;
      if (!booting) booting = boot();
      else if (app) { app.refresh(); setTimeout(() => app?.focus(), 0); handOverSoon(); }
    },
    refresh() { app?.refresh(); },
    focus() { wantFocus = true; app?.focus(); },
    isBusy: () => Boolean(app?.isBusy()),
    /** 打开旧对话里的一段（台面气泡认的那个根编号）；null = 气泡里是新的一段 */
    openRoot(rootId) { wantRoot = rootId; handOverSoon(); },
    /** 打开新对话里的一段（她先开口写进去的那段，推送点进来时用） */
    openThread(threadId) { wantThread = threadId; handOverSoon(); },
    /** 现在开着哪一段（没加载完或是新对话就是 null） */
    currentThread: () => app?.currentThread?.() ?? null,
    dispose() { disposed = true; app?.dispose(); app = null; },
  };
}
