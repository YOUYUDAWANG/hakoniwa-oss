// 姿态四：「虹夏自留地」（sanctuary-view.js）
// 设计准则：
// - 画廊级陈列馆质感：左侧精巧藏品目录与虹夏手记，右侧画框承载她亲手写给你的微应用与小惊喜。
// - 物理安全边界：iframe 强制固定 sandbox="allow-scripts"（严格禁止赋予同源权限），内注严格 CSP；
// - 通信安全：使用现代 Origin.from(event) 校验不透明源（opaque origin）并严格核对 event.source === iframe.contentWindow，
//   仅放行 kv.get / kv.set / context.read_safe / talk.tell_nijika 四类数据消息。
//   主页嵌入时，页面还可以报 frame.resize（只有一个高度数字），宿主把画框撑到内容高度，上限 70vh。
//   界面文案零技术黑话。

import { createDeskKitWidget, isDeskKitCreation } from "./desk-kit-widget.js";
import { getCreationTheme, getCreationThemeCss } from './creation-theme.js';
import { getResolvedSpaceAppearance } from './space-appearance.js';
import { api, el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { createWhispersView } from './whispers-view.js';
import {
  fetchSanctuaryCreations,
  setCreationPlacement,
  fetchSanctuaryDetail,
  markSanctuarySeen,
  toggleSanctuaryHeart,
  sanctuaryKvGet,
  sanctuaryKvSet,
  cleanSpaceCopy,
  fetchCompanionPulse,
  normalizeCompanionPulse,
  scrubCompanionText,
  dismissNijikaThought,
  isViewerSessionSync,
} from './space-api.js';

const DEFAULT_VISIBLE_THOUGHTS = 3;

function firstConciseSentence(text = '', maxChars = 72) {
  const normalized = String(text || '').replace(/\s+/g, ' ').trim();
  if (!normalized) return '';
  const match = normalized.match(/^(.+?[。！？!?])/);
  const sentence = (match ? match[1] : normalized).trim();
  if (sentence.length <= maxChars) return sentence;
  return `${sentence.slice(0, maxChars - 1)}…`;
}

function pickThoughtOneLiner({ questionText = '', toSayText = '', viewText = '' }) {
  if (questionText) {
    return { isQuestion: true, text: questionText };
  }
  if (toSayText) {
    return { isQuestion: false, text: firstConciseSentence(toSayText) };
  }
  if (viewText) {
    return { isQuestion: false, text: firstConciseSentence(viewText) };
  }
  return { isQuestion: false, text: '' };
}

const STRICT_SRCDOC_CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none';";

// 只在主页嵌入时注入。量的是内容高度：先把 html/body 从 100% / 100vh 松开，百分比高度才会按内容算。
// 自留地全页不注入，画框继续用全高布局。
// 标准模式下 documentElement.scrollHeight 至少是当前 iframe 视口，不能拿来当内容高度，否则画框只能变高、不能变矮。
const EMBED_FIT_SCRIPT = `<script data-hakoniwa-embed-fit>
(function () {
  var last = 0;
  var measuring = false;
  var queued = false;
  function restore(saved) {
    for (var i = 0; i < saved.length; i++) saved[i][0].style.cssText = saved[i][1];
  }
  function relax(el, saved) {
    saved.push([el, el.style.cssText]);
    el.style.setProperty('height', 'max-content', 'important');
    el.style.setProperty('min-height', '0', 'important');
    el.style.setProperty('max-height', 'none', 'important');
    el.style.setProperty('overflow', 'visible', 'important');
  }
  function measure() {
    var html = document.documentElement;
    var body = document.body;
    if (!body) return 0;
    var view = html.clientHeight || window.innerHeight || 0;
    var saved = [];
    var targets = [html, body];
    var nodes = body.querySelectorAll('*');
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      var cs = getComputedStyle(el);
      var h = parseFloat(cs.height);
      var minH = parseFloat(cs.minHeight);
      var near = view > 0 && ((h && Math.abs(h - view) <= 8) || (minH && Math.abs(minH - view) <= 8));
      if (near) targets.push(el);
    }
    for (var j = 0; j < targets.length; j++) relax(targets[j], saved);
    // 根元素的 scrollHeight 在标准模式下至少等于当前视口。放进最大值后，画框一旦长高就再也矮不回去。
    // offsetHeight 跟内容盒走，内容短于视口时会小于 scrollHeight。
    var content = Math.max(body.scrollHeight || 0, body.offsetHeight || 0, html.offsetHeight || 0);
    restore(saved);
    return Math.ceil(content || 0);
  }
  // 量高会临时改 style。这段时间先摘掉属性监听，避免自己的改动再触发一轮。
  var treeWatch = null;
  var TREE_WATCH = {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ['class', 'style', 'hidden', 'open'],
  };
  function pauseTreeWatch() {
    if (treeWatch) treeWatch.disconnect();
  }
  function resumeTreeWatch() {
    if (!treeWatch || !document.documentElement) return;
    treeWatch.observe(document.documentElement, TREE_WATCH);
  }
  function report() {
    if (measuring) {
      queued = true;
      return;
    }
    if (queued) return;
    queued = true;
    requestAnimationFrame(function () {
      queued = false;
      pauseTreeWatch();
      measuring = true;
      var h = 0;
      try { h = measure(); } catch (err) { h = 0; }
      measuring = false;
      resumeTreeWatch();
      var pending = queued;
      queued = false;
      if (h && Math.abs(h - last) > 1) {
        last = h;
        try { parent.postMessage({ type: 'frame.resize', height: h }, '*'); } catch (err) {}
      }
      if (pending) report();
    });
  }
  function arm() {
    report();
    if (window.ResizeObserver) {
      var ro = new ResizeObserver(report);
      ro.observe(document.documentElement);
      if (document.body) ro.observe(document.body);
    }
    // 外壳若是 height:100% 这类百分比，只切换 class / style / hidden / open 展开或收起已有内容时，外壳尺寸不变，
    // ResizeObserver 不响；子节点也没增减，只听 childList 同样不响。属性和整棵树都要听。
    if (window.MutationObserver && document.documentElement) {
      treeWatch = new MutationObserver(report);
      resumeTreeWatch();
    }
    window.addEventListener('resize', report);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(report);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', arm);
  else arm();
  window.addEventListener('load', report);
})();
</script>`;

const KIND_LABELS = {
  mini_tool: '趁手小工具',
  interactive_note: '互动手记',
  taste_board: '品味陈列板',
  surprise: '假日小惊喜',
};

export function injectStrictCsp(html = '', { embedded = false } = {}) {
  // 字节 0 前置严格 CSP，并显式开启 <body>，既杜绝 <!-- <head> --> / <header> / 伪造 CSP 绕过，
  // 又确保无 <head> 的裸 <script> 小工具执行时 document.body 已就绪（完整文档的 html/body 属性按 HTML5 规范自动合并）
  const raw = String(html || '').replace(/^\s*<!doctype[^>]*>/i, '');
  const fitCss = getCreationTheme(getResolvedSpaceAppearance());
  const headExtra = `<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="${STRICT_SRCDOC_CSP}">${fitCss}`;
  const doc = `<!DOCTYPE html><head><meta charset="utf-8">${headExtra}</head><body>${raw}`;
  if (!embedded) return doc;
  if (/<\/body>/i.test(doc)) return doc.replace(/<\/body>/i, `${EMBED_FIT_SCRIPT}</body>`);
  return `${doc}${EMBED_FIT_SCRIPT}</body>`;
}

// 遵循 modern-web-guidance (validate-origins)：优先采用 Origin.from(event) 判定沙盒不透明源，杜绝字符串误判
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

export function createSanctuaryView({
  initialSlug = '',
  tabs = null,
  embedded = false,
  previous = false,
  onDetail,
  companionPulse = null,
  getSafeContext = () => ({}),
  onAskNijika,
  onPresenceChange,
}) {
  let creations = [];
  let thoughts = companionPulse
    ? (Array.isArray(companionPulse.nijikaThoughts)
        ? companionPulse.nijikaThoughts
        : normalizeCompanionPulse(companionPulse).nijikaThoughts)
    : [];
  let pulseIsViewer = Boolean(companionPulse?.isViewer || companionPulse?.read_only || companionPulse?.is_viewer);
  const expandedThoughtKeys = new Set();
  let showAllThoughts = false;
  let activeItem = null;
  let activeDetail = null;
  let selection = 0;
  let disposed = false;
  let loading = true;
  // 正在小工具里操作时她想换一件：先记着，松手后再开，别冲掉他填的东西（ref）
  let pendingOpenSlug = '';
  let forceHoldOpen = false; // 夹具：模拟 iframe 焦点

  const root = el('section', {
    class: 'sp-posture sp-sanctuary-posture',
    'aria-label': '自留地',
  });

  const thoughtsExhibit = el('section', {
    class: 'sp-thoughts-exhibit',
    'aria-label': '想法与笔记',
    hidden: true,
  });
  const listContainer = el('div', { class: 'sp-sanc-list' });
  const stageHeader = el('header', { class: 'sp-sanc-stage-head' });
  const wordsBar = el('p', { class: 'sp-sanc-words' });

  // 严守零信任红线：仅赋予 allow-scripts，绝不附加同源特权
  function createSandboxFrame() {
    return el('iframe', {
      class: 'sp-sanc-iframe',
      sandbox: 'allow-scripts',
      referrerpolicy: 'no-referrer',
      title: '自留地小工具画框',
    });
  }
  let sandboxFrame = createSandboxFrame();

  const frameStage = el('div', { class: 'sp-sanc-frame-wrap' }, sandboxFrame);

  function ensureSandboxFrameMounted() {
    if (sandboxFrame.parentNode === frameStage && frameStage.childNodes.length === 1) return;
    // Chrome 158 下对曾拆离 DOM 后重插的 sandbox iframe 赋 srcdoc 会得到 0×0 空白盒，需重建新节点
    sandboxFrame = createSandboxFrame();
    frameStage.replaceChildren(sandboxFrame);
  }

  let reportedEmbedHeight = 0;

  function embeddedCapPx() {
    const raw = getComputedStyle(root).maxHeight;
    const n = parseFloat(raw);
    if (Number.isFinite(n) && /px$/i.test(raw) && n > 0) return Math.floor(n);
    return Math.floor(window.innerHeight * 0.7);
  }

  function applyEmbeddedHeight(contentPx) {
    if (!embedded) return;
    const content = Math.ceil(Number(contentPx));
    if (!Number.isFinite(content) || content <= 0 || content > 100000) return;
    reportedEmbedHeight = content;
    const next = Math.min(content, Math.max(1, embeddedCapPx()));
    sandboxFrame.style.height = `${next}px`;
  }

  function onHostResize() {
    if (reportedEmbedHeight > 0) applyEmbeddedHeight(reportedEmbedHeight);
  }

  if (embedded) window.addEventListener('resize', onHostResize);

  const galleryRail = el('aside', { class: 'sp-glass-card sp-sanc-rail' },
    el('div', { class: 'sp-sanc-rail-head' },
      el('div', {},
        el('span', { class: 'sp-kicker-pill' }, '实验空间'),
        el('h1', { class: 'sp-sanc-rail-title' }, '自留地'),
      ),
      el('button', {
        type: 'button',
        class: 'sp-icon-btn',
        title: '定制一个新的小工具',
        'aria-label': '定制新小工具',
        onclick: () => {
          if (onAskNijika) {
            onAskNijika({
              area: '自留地',
              title: '新建小工具',
              prompt: '在自留地帮我做一个顺手的小工具：',
              focusInput: true,
            });
          }
        },
      }, spIcon('sparkles')),
    ),
    listContainer,
    // 2026-11-22：她和爱丽丝两个人的对话（whispers-view.js）不另开一页，从她自己的地方进：点了右边换成对话，点左边任何一件作品回来。
    embedded ? null : el('button', { type: 'button', class: 'sp-sanc-whispers', onclick: () => showWhispers(root.dataset.whispers !== '1') }, '她和爱丽丝的悄悄话'),
  );
  let whispers = null;
  function showWhispers(on) {
    if (on && !whispers) { whispers = createWhispersView(); atelier.append(whispers.root); }
    root.dataset.whispers = on ? '1' : '0';
    if (on) whispers.reveal();
  }
  listContainer.addEventListener('click', () => showWhispers(false));

  const showcaseCard = el('div', { class: 'sp-glass-card sp-sanc-showcase' },
    stageHeader,
    wordsBar,
    frameStage,
  );

  const atelier = el('div', {
    class: 'sp-sanc-atelier',
    'aria-label': '自留地',
  }, galleryRail, showcaseCard);

  const layoutEl = el('div', { class: 'sp-sanc-layout' }, tabs, thoughtsExhibit, atelier);
  root.append(layoutEl);
  root.classList.toggle('is-embedded-creation', embedded);

  function buildThoughtPrompt(t) {
    const cleanTitle = scrubCompanionText(t.title || '');
    if (t.toSay) {
      return `看到你在想「${cleanTitle}」——你说「${t.toSay}」，我们聊聊这个：`;
    }
    if (t.question) {
      return `关于你在替我琢磨的「${t.question}」，我想跟你说：`;
    }
    return `看到你在想「${cleanTitle}」，我们聊聊这个吧：`;
  }

  function thoughtRowKey(t) {
    return String(t?.id ?? t?.key ?? t?.title ?? '');
  }

  function toggleThoughtExpand(key) {
    if (!key) return;
    if (expandedThoughtKeys.has(key)) expandedThoughtKeys.delete(key);
    else expandedThoughtKeys.add(key);
    renderThoughts();
  }

  async function muteThought(t) {
    const key = thoughtRowKey(t);
    const numId = Number(t?.id);
    if (!Number.isFinite(numId) || numId <= 0) return;
    const snapshot = [...thoughts];
    thoughts = thoughts.filter((item) => thoughtRowKey(item) !== key);
    expandedThoughtKeys.delete(key);
    renderThoughts();
    try {
      await dismissNijikaThought(numId);
      toast('已收起这条惦记');
    } catch {
      thoughts = snapshot;
      renderThoughts();
      toast('暂时没收起，请再试一次', 'error');
    }
  }

  function renderThoughts() {
    const activeEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusThoughtKey = activeEl && thoughtsExhibit.contains(activeEl) ? (activeEl.closest('[data-thought-key]')?.dataset?.thoughtKey || '') : '';
    const focusRole = focusThoughtKey
      ? (activeEl.dataset?.focusRole
        || (activeEl.classList.contains('sp-thought-expand-btn') ? 'expand' : (activeEl.classList.contains('sp-thought-trigger') ? 'trigger' : '')))
      : (activeEl && thoughtsExhibit.contains(activeEl) && activeEl.classList.contains('sp-thoughts-more') ? 'more' : '');

    const list = Array.isArray(thoughts) ? thoughts : [];
    const hasItems = list.length > 0;
    thoughtsExhibit.hidden = !hasItems;
    layoutEl.classList.toggle('has-thoughts', hasItems);
    if (!hasItems) {
      thoughtsExhibit.replaceChildren();
      return;
    }

    const sorted = [...list].sort((a, b) => {
      const qa = scrubCompanionText(a?.question || '') ? 1 : 0;
      const qb = scrubCompanionText(b?.question || '') ? 1 : 0;
      return qb - qa;
    });
    const askCount = sorted.filter((t) => Boolean(scrubCompanionText(t?.question || ''))).length;
    const visible = showAllThoughts ? sorted : sorted.slice(0, DEFAULT_VISIBLE_THOUGHTS);
    const hiddenCount = Math.max(0, sorted.length - visible.length);
    const readOnly = Boolean(pulseIsViewer || isViewerSessionSync());

    const rows = visible.map((t) => {
      const key = thoughtRowKey(t);
      const isOpen = expandedThoughtKeys.has(key);
      const titleText = scrubCompanionText(t.title || '新记下的想法');
      const viewText = scrubCompanionText(t.view || '');
      const questionText = scrubCompanionText(t.question || '');
      const toSayText = scrubCompanionText(t.toSay || t.to_say || '');
      const timeLabel = t.timeText || '';
      const oneLiner = pickThoughtOneLiner({ questionText, toSayText, viewText });
      const hasDetailToSay = Boolean(toSayText && toSayText !== oneLiner.text);
      const hasDetailView = Boolean(viewText && viewText !== oneLiner.text && viewText !== toSayText);
      const hasDetail = hasDetailToSay || hasDetailView || Boolean(oneLiner.text);
      const canMute = !readOnly && Number.isFinite(Number(t?.id)) && Number(t.id) > 0;

      const triggerEl = el('button', {
        type: 'button',
        class: 'sp-thought-trigger',
        'aria-expanded': String(isOpen),
        onclick: () => toggleThoughtExpand(key),
      },
        el('div', { class: 'sp-thought-head' },
          el('span', {
            class: `sp-thought-dot${oneLiner.isQuestion ? ' is-ask' : ''}`,
            'aria-hidden': 'true',
          }),
          el('h2', { class: 'sp-thought-title' }, titleText),
          timeLabel ? el('span', { class: 'sp-thought-time num' }, timeLabel) : null,
        ),
        oneLiner.text
          ? el('p', { class: 'sp-thought-summary' },
              oneLiner.isQuestion ? el('span', { class: 'sp-thought-ask-prefix' }, '问：') : null,
              el('span', {}, oneLiner.text),
            )
          : null,
      );

      const chatBtn = el('button', {
        type: 'button',
        class: 'sp-thought-chat-btn',
        'data-focus-role': 'chat',
        'aria-label': `跟她聊聊「${titleText}」`,
        onclick: () => {
          if (onAskNijika) {
            onAskNijika({
              area: '她在想什么',
              title: titleText,
              prompt: buildThoughtPrompt({ ...t, title: titleText, question: questionText, toSay: toSayText }),
              focusInput: true,
            });
          }
        },
      }, spIcon('chat'), el('span', {}, '聊聊'));

      const muteBtn = canMute
        ? el('button', {
            type: 'button',
            class: 'sp-thought-mute-btn',
            'data-focus-role': 'mute',
            title: '知道了，收起这条惦记',
            onclick: () => muteThought(t),
          }, '知道了')
        : null;

      const expandBtn = hasDetail
        ? el('button', {
            type: 'button',
            class: `sp-thought-expand-btn${isOpen ? ' is-open' : ''}`,
            'data-focus-role': 'expand',
            'aria-expanded': String(isOpen),
            'aria-label': isOpen ? '收起详情' : '展开详情',
            onclick: () => toggleThoughtExpand(key),
          }, spIcon('chevronRight'))
        : null;

      const detailPanel = isOpen && (hasDetailToSay || hasDetailView)
        ? el('div', { class: 'sp-thought-detail' },
            hasDetailToSay ? el('p', { class: 'sp-thought-tosay' }, `「${toSayText}」`) : null,
            hasDetailView
              ? el('details', { class: 'sp-thought-origin' },
                  el('summary', {}, '查看来龙去脉'),
                  el('p', { class: 'sp-thought-view' }, viewText),
                )
              : null,
          )
        : null;

      return el('article', { class: `sp-thought-row${isOpen ? ' is-open' : ''}`, 'data-thought-key': key },
        el('div', { class: 'sp-thought-main' },
          triggerEl,
          el('div', { class: 'sp-thought-actions' }, chatBtn, muteBtn, expandBtn),
        ),
        detailPanel,
      );
    });

    const moreToggle = sorted.length > DEFAULT_VISIBLE_THOUGHTS
      ? el('button', {
          type: 'button',
          class: `sp-thoughts-more${showAllThoughts ? ' is-open' : ''}`,
          'aria-expanded': String(showAllThoughts),
          onclick: () => {
            showAllThoughts = !showAllThoughts;
            renderThoughts();
          },
        },
          el('span', {}, showAllThoughts ? '收起较早的几条' : `还有 ${hiddenCount} 条较早的惦记`),
          spIcon('chevronRight'),
        )
      : null;

    thoughtsExhibit.replaceChildren(...[
      el('div', { class: 'sp-thoughts-head' },
        el('span', { class: 'sp-kicker-pill' }, '她在想什么'),
        askCount > 0 ? el('span', { class: 'sp-thoughts-count num' }, `${askCount} 件等你搭话`) : null,
      ),
      el('div', { class: 'sp-thoughts-list' }, ...rows),
      moreToggle,
    ].filter(Boolean));
    if (focusRole === 'more') {
      moreToggle?.focus({ preventScroll: true });
    } else if (focusThoughtKey && focusRole) {
      const row = [...thoughtsExhibit.querySelectorAll('.sp-thought-row')].find((r) => r.dataset.thoughtKey === focusThoughtKey);
      const roleSelector = {
        expand: '.sp-thought-expand-btn',
        trigger: '.sp-thought-trigger',
        chat: '.sp-thought-chat-btn',
        mute: '.sp-thought-mute-btn',
      }[focusRole];
      const target = roleSelector ? row?.querySelector(roleSelector) : null;
      target?.focus({ preventScroll: true });
    }
  }

  let controlValues = {};
  let saveControls = Promise.resolve();
  async function onWindowMessage(event) {
    if (!isTrustedSandboxEvent(event, sandboxFrame)) return;
    const msg = event.data;
    if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return;
    if (msg.type === 'frame.resize') {
      applyEmbeddedHeight(msg.height);
      return;
    }
    // 旧版只在独立画框内运行。不能操作原件、发话或读取任何宿主信息。
    if (previous || !activeDetail) return;
    const targetSlug = activeDetail.slug || activeDetail.id;
    if (!targetSlug) return;

    const sourceWindow = event.source;
    const reply = (payload) => {
      if ((activeDetail?.slug || activeItem?.slug || activeItem?.id) !== targetSlug) return;
      try { sourceWindow?.postMessage(payload, '*'); } catch { /* ignore */ }
    };

    if (msg.type === 'kv.get' && typeof msg.key === 'string') {
      try {
        const val = await sanctuaryKvGet(targetSlug, msg.key);
        if (msg.key === 'chat_controls' && activeDetail?.slug === targetSlug && val) {
          controlValues = {...(JSON.parse(val).controls || {}), ...controlValues};
        }
        reply({ type: 'kv.get.result', key: msg.key, ok: true, value: val, reqId: msg.reqId });
      } catch {
        reply({ type: 'kv.get.result', key: msg.key, ok: false, reqId: msg.reqId });
      }
    } else if (msg.type === 'kv.set' && typeof msg.key === 'string') {
      try {
        if (msg.key === 'chat_controls') {
          const {id, slug, version, title} = activeDetail;
          const v = JSON.parse(msg.value);
          if (!activeDetail.reader_script || v.id !== id || v.slug !== slug || v.version !== version || document.activeElement !== sandboxFrame) return;
          const entries = Object.entries(v.controls || {});
          if (!entries.length || entries.length > 64 || !entries.every(([k,n]) =>
            /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(k) && !['constructor','prototype'].includes(k) &&
            (typeof n === 'boolean' || (Number.isFinite(n) && Math.abs(n) <= 1e15)))) return;
          controlValues = {...controlValues, ...Object.fromEntries(entries)};
          const selected = {...controlValues};
          root.dispatchEvent(new CustomEvent('hakoniwa:kit-focus', {bubbles:true, detail:{
            title, area:'作品', scope:{area:'sanctuary',object:'slug:'+slug},
            readKitSnapshot:()=>({id, slug, version, state:selected}),
          }}));
          saveControls = saveControls.catch(()=>{}).then(()=>sanctuaryKvSet(slug, msg.key, msg.value));
          await saveControls;
        } else await sanctuaryKvSet(targetSlug, msg.key, msg.value ?? '');
        reply({ type: 'kv.set.result', key: msg.key, ok: true, reqId: msg.reqId });
      } catch {
        reply({ type: 'kv.set.result', key: msg.key, ok: false, reqId: msg.reqId });
      }
    } else if (msg.type === 'context.read_safe') {
      const ctx = getSafeContext ? getSafeContext() : {};
      reply({
        type: 'context.read_safe.result',
        context: {
          cartridge: ctx.cartridge || 'sunlit',
          hour: new Date().getHours(),
          songTitle: ctx.songTitle || '',
        },
        reqId: msg.reqId,
      });
    } else if (msg.type === 'talk.tell_nijika' && typeof msg.text === 'string' && msg.text.trim()) {
      if (onAskNijika) {
        const slug = activeDetail?.slug || activeItem?.slug || '';
        onAskNijika({
          area: `自留地 · ${activeItem?.title || '小礼物'}`,
          title: activeItem?.title || '手作小工具',
          prompt: cleanSpaceCopy(msg.text.trim()),
          ...(slug ? { scope: { area: 'sanctuary', object: `slug:${slug}` } } : {}),
          focusInput: true,
        });
      }
    }
  }

  window.addEventListener('message', onWindowMessage);
  // 等用户把焦点交回聊天，再读取最新版本，避免正在拖动的控件被替换。
  function resumeRefresh() {
    if (!disposed && !isUsingSandbox()) void onResourceChange();
  }
  const onResourceChange = async (ev) => {
    const detail = ev?.detail;
    if (previous || (embedded && detail?.slug && detail.slug !== initialSlug)) return;
    if (detail && detail.collection && detail.collection !== 'sanctuary') return;
    const visit = selection;
    const displayed = activeDetail;
    // 列表与当前详情都跟：虹夏 MCP 新建/改/删后开着自留地要马上看见
    try {
      const list = await fetchSanctuaryCreations();
      if (disposed) return;
      if (Array.isArray(list) && !list.unavailable) creations = list;
      if (activeItem) {
        const match = creations.find((c) => c.id === activeItem.id || c.slug === activeItem.slug);
        if (match) activeItem = match;
      }
      renderRail();
    } catch { /* 列表读失败时保留当前 */ }
    if (!displayed || selection !== visit || activeDetail !== displayed) return;
    try {
      const next = await fetchSanctuaryDetail(displayed.slug);
      if (disposed || selection !== visit || activeDetail !== displayed || next?.slug !== displayed.slug) return;
      if (next.id !== displayed.id) { hidePreview(); return; }
      if (next.version === displayed.version) {
        displayed.user_heart = next.user_heart;
        displayed.shelf_area = next.shelf_area;
        onDetail?.(displayed);
      } else if (next.version > displayed.version) {
        // 正在小工具里操作：别重注 iframe 冲掉他填的东西（ref）
        if (isUsingSandbox()) {
          if (embedded) window.addEventListener('focusin', resumeRefresh, { once: true });
          return;
        }
        activeDetail = next;
        if (activeItem && (activeItem.slug === next.slug || activeItem.id === next.id)) {
          activeItem = { ...activeItem, ...next };
        }
        renderShowcase();
      }
    } catch (err) {
      // 刷新失败仍保留正在操作的工具；但这件作品已明确不可读时，旧画框也不能继续用。
      if (!disposed && selection === visit && activeDetail === displayed && accessDenied(err)) hidePreview();
    }
  };
  window.addEventListener('hakoniwa:resource-changed', onResourceChange);

  function renderRail() {
    if (loading) {
      listContainer.replaceChildren(el('p', { class: 'sp-muted-note' }, '正在打开陈列匣…'));
      return;
    }
    if (!creations.length) {
      listContainer.replaceChildren(
        el('div', { class: 'sp-empty-inline' },
          el('p', {}, '她给你做的小工具都收在这里。'),
        ),
      );
      return;
    }
    const activeItemKey = document.activeElement instanceof HTMLElement && listContainer.contains(document.activeElement)
      ? (document.activeElement.closest('.sp-sanc-item')?.dataset?.creationKey || '')
      : '';
    const noneOfHers = creations.length > 0 && creations.every((c) => c.is_sample);
    listContainer.replaceChildren(...(noneOfHers ? [el('p', { class: 'sp-muted-note sp-sanc-empty-note' }, '还没有自定义小工具。下面两件是内置示例。')] : []), ...creations.map((c) => {
      const isCur = activeItem && (c.id === activeItem.id || c.slug === activeItem.slug);
      const isUnseen = !c.seen_at && !c.is_sample;   // 样品不亮新点
      return el('button', {
        type: 'button',
        class: `sp-sanc-item${isCur ? ' is-active' : ''}`,
        'data-creation-key': String(c.slug || c.id || ''),
        onclick: () => {
          // 用户自己点另一件：放弃寄存的切作品（ref）
          pendingOpenSlug = '';
          forceHoldOpen = false;
          if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
            window.__hkSancPendingOpen = '';
          }
          selectCreation(c);
        },
      },
        el('div', { class: 'sp-sanc-item-top' },
          el('strong', {}, cleanSpaceCopy(c.title)),
          isUnseen ? el('span', { class: 'sp-new-dot', title: '新作品' }) : null,
        ),
        el('span', { class: 'sp-sanc-item-kind' }, c.is_sample ? '内置示例' : (KIND_LABELS[c.kind] || '小工具')),
      );
    }));
    if (activeItemKey) {
      const btn = [...listContainer.querySelectorAll('.sp-sanc-item')].find((b) => b.dataset.creationKey === activeItemKey);
      btn?.focus({ preventScroll: true });
    }
  }

  let nativeKit = null;

  const accessDenied = err => err?.status === 401 || err?.status === 403;
  function hidePreview() {
    ++selection;
    activeItem = activeDetail = null;
    controlValues = {};
    nativeKit?.dispose();
    nativeKit = null;
    stageHeader.replaceChildren();
    wordsBar.hidden = true;
    wordsBar.textContent = '';
    frameStage.replaceChildren(el('p', { role: 'status' }, '暂时无法查看这件小工具。'));
    renderRail();
  }

  function renderOpening(item, failed = false) {
    nativeKit?.dispose();
    nativeKit = null;
    stageHeader.replaceChildren(el('h2', { class: 'sp-sanc-main-title' }, cleanSpaceCopy(item.title)));
    wordsBar.hidden = true;
    frameStage.replaceChildren(el('div', { class: 'sp-empty-inline' },
      el('p', { role: 'status' }, failed ? '暂时打不开这件小工具。' : '正在打开这件小工具…'),
      failed ? el('button', {
        type: 'button', class: 'sp-chip-btn', onclick: () => { void selectCreation(item); },
      }, '重试打开') : null,
    ));
  }

  async function selectCreation(item) {
    if (!item || disposed) return;
    const visit = ++selection;
    const key = item.slug || item.id;
    activeItem = item;
    activeDetail = null;
    renderRail();
    if (!item.code_html) renderOpening(item);
    let detail;
    try {
      detail = item.code_html ? item : await fetchSanctuaryDetail(key, { previous });
      if (!detail || !(detail.slug || detail.id)) throw new Error('缺少作品详情');
      if (previous && detail.preview !== true) throw new Error('找不到上一版');
    } catch (err) {
      if (!disposed && selection === visit) {
        if (accessDenied(err)) hidePreview();
        else renderOpening(item, true);
      }
      return;
    }
    if (disposed || selection !== visit) return;
    activeDetail = detail;

    if (!previous && !item.seen_at) {
      item.seen_at = new Date().toISOString();
      markSanctuarySeen(key);
      renderRail();
    }

    renderShowcase();
    if (onPresenceChange) {
      onPresenceChange({
        creationSlug: item.slug || String(item.id),
        label: `自留地 · ${cleanSpaceCopy(item.title)}`,
      });
    }
  }

  function renderShowcase() {
    nativeKit?.dispose();
    nativeKit = null;
    if (!activeDetail) {
      ensureSandboxFrameMounted();
      stageHeader.replaceChildren(el('h2', { class: 'sp-card-h2' }, '还没有小工具'));
      wordsBar.textContent = '在对话里说想要什么小工具，做好了会出现在这里。';
      if (embedded) {
        reportedEmbedHeight = 0;
        sandboxFrame.style.height = '';
      }
      sandboxFrame.srcdoc = injectStrictCsp('<body style="font-family:sans-serif;display:grid;place-items:center;height:90vh;color:#78716c">暂无小工具</body>', { embedded });
      return;
    }

    onDetail?.(activeDetail);
    const hearted = Number(activeDetail.user_heart || 0) > 0;
    let heartBusy = false;
    const heartBtn = el('button', {
      type: 'button',
      class: `sp-chip-btn sp-heart-btn${hearted ? ' is-hearted' : ''}`,
      'aria-pressed': String(hearted),
      onclick: async () => {
        if (heartBusy) return;
        heartBusy = true;
        heartBtn.disabled = true;
        const prevVal = Number(activeDetail.user_heart || 0) > 0 ? 1 : 0;
        const nextVal = prevVal ? 0 : 1;
        const syncHeartBtn = (on) => {
          heartBtn.classList.toggle('is-hearted', on);
          heartBtn.setAttribute('aria-pressed', String(on));
          heartBtn.replaceChildren(spIcon(on ? 'heartFill' : 'heart'), el('span', {}, on ? '已收藏' : '收藏'));
        };
        activeDetail.user_heart = nextVal;
        if (activeItem) activeItem.user_heart = nextVal;
        syncHeartBtn(Boolean(nextVal));
        try {
          await toggleSanctuaryHeart(activeDetail.slug || activeDetail.id, nextVal);
          if (nextVal) toast('已收藏这件小工具');
        } catch (err) {
          activeDetail.user_heart = prevVal;
          if (activeItem) activeItem.user_heart = prevVal;
          syncHeartBtn(Boolean(prevVal));
          toast(err?.message || '收藏没存上，请重试', 'error');
        } finally {
          heartBusy = false;
          heartBtn.disabled = false;
        }
      },
    }, spIcon(hearted ? 'heartFill' : 'heart'), el('span', {}, hearted ? '已收藏' : '收藏'));

    const tweakBtn = el('button', {
      type: 'button',
      class: 'sp-chip-btn',
      onclick: () => {
        if (onAskNijika) {
          const context = nativeKit?.getContext();
          onAskNijika({
            ...context,
            area: '自留地改造',
            title: cleanSpaceCopy(activeDetail.title),
            prompt: `修改已有作品 slug=${activeDetail.slug}（当前版本 ${activeDetail.version}），保留已有输入数据，不新建另一件。关于「${cleanSpaceCopy(activeDetail.title)}」，我想顺手加个小细节：`,
            scope: context?.scope || { area: 'sanctuary', object: `slug:${activeDetail.slug}` },
            focusInput: true,
          });
        }
      },
    }, spIcon('chat'), el('span', {}, '改进这件'));

    const placementBtn = el('button', {
      type:'button', class:'sp-ghost-link',
      onclick:async () => {
        placementBtn.disabled = true;
        try { await setCreationPlacement(activeDetail.id, activeDetail.placement === 'desk' ? 'library' : 'desk'); await init(activeDetail.slug); }
        catch { toast('没放好，请再试一次', 'error'); placementBtn.disabled = false; }
      },
    }, activeDetail.placement === 'desk' ? '从主页收起' : '放到主页');
    // 改过的作品能退回上一版（计划阶段 6.3）：退回本身记成新的一版，还能再退
    const revertBtn = activeDetail.version > 1 ? el('button', {
      type: 'button', class: 'sp-ghost-link',
      onclick: async () => {
        revertBtn.disabled = true;
        try {
          const r = await api(`/api/sanctuary/creations/${encodeURIComponent(activeDetail.slug)}/revert`, { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' } });
          toast(`退回到第 ${r.reverted_to} 版的样子了`);
          await init(activeDetail.slug);
        } catch (err) { toast(err?.message || '没退回去', 'error'); revertBtn.disabled = false; }
      },
    }, '退回上一版') : null;
    stageHeader.replaceChildren(
      el('div', { class: 'sp-sanc-title-group' },
        el('span', { class: 'sp-pill-tag' }, activeDetail.is_sample ? '示例' : (KIND_LABELS[activeDetail.kind] || '小工具')),
        el('h2', { class: 'sp-sanc-main-title' }, cleanSpaceCopy(activeDetail.title)),
      ),
      el('div', { class: 'sp-sanc-head-actions' }, ...(activeDetail.is_sample ? [] : [revertBtn, placementBtn, tweakBtn, heartBtn].filter(Boolean))),
    );

    const words = activeDetail.is_sample ? '' : cleanSpaceCopy(activeDetail.nijika_words || '');
    wordsBar.textContent = activeDetail.is_sample
      ? '这是内置示例，她做的小工具会出现在这里。'
      : (words ? `「${words}」` : '');
    wordsBar.hidden = !words && !activeDetail.is_sample;

    if (isDeskKitCreation(activeDetail)) {
      nativeKit = createDeskKitWidget(activeDetail, {onAskNijika});
      tweakBtn.disabled = true;
      nativeKit.ready.then(() => { tweakBtn.disabled = !nativeKit?.getContext(); });
      frameStage.replaceChildren(nativeKit.root);
    } else {
      ensureSandboxFrameMounted();
      // 再次锁死 sandbox 属性，确保始终仅保留 allow-scripts
      sandboxFrame.setAttribute('sandbox', 'allow-scripts');
      if (embedded) {
        reportedEmbedHeight = 0;
        sandboxFrame.style.height = '';
      }
      controlValues = {};
      sandboxFrame.srcdoc = injectStrictCsp((activeDetail.code_html || '') + (activeDetail.reader_script || ''), { embedded });
    }
  }

  async function refreshThoughts() {
    try {
      const pulse = await fetchCompanionPulse();
      thoughts = Array.isArray(pulse?.nijikaThoughts) ? pulse.nijikaThoughts : [];
      pulseIsViewer = Boolean(pulse?.isViewer);
      renderThoughts();
    } catch {
      // 静默降级：获取失败时不阻塞自留地展示
    }
  }

  async function init(preferSlug = '') {
    if (disposed) return;
    // 聊天里已知作品，不等整个作品库，也不误选列表的第一件。
    if (embedded && preferSlug) return selectCreation({slug: preferSlug, title: previous ? '上一版' : '互动内容'});
    const visit = selection;
    loading = true;
    renderThoughts();
    renderRail();
    const creationsTask = fetchSanctuaryCreations();
    const thoughtsTask = companionPulse === null ? refreshThoughts() : Promise.resolve();
    const list = await creationsTask;
    if (disposed) return;
    creations = list;
    loading = false;
    let pick = preferSlug && creations.find((c) => c.slug === preferSlug || String(c.id) === String(preferSlug));
    if (preferSlug && !pick) {
      try {
        pick = await fetchSanctuaryDetail(preferSlug);
      } catch (err) {
        if (accessDenied(err)) {
          if (!disposed && visit === selection) hidePreview();
          return;
        }
      }
    }
    if (!pick && !embedded) pick = creations[0];
    renderRail();
    if (!disposed && visit === selection) {
      if (pick) await selectCreation(pick);
      else renderShowcase();
    }
    await thoughtsTask;
  }

  function currentSlugKey() {
    return String(activeDetail?.slug || activeItem?.slug || activeDetail?.id || activeItem?.id || '');
  }

  function isUsingSandbox() {
    return forceHoldOpen || document.activeElement === sandboxFrame;
  }

  function flushPendingOpenSlug() {
    const pending = pendingOpenSlug;
    pendingOpenSlug = '';
    forceHoldOpen = false;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkSancPendingOpen = '';
      if (pending) window.__hkSancFlushedOpen = pending;
    }
    if (pending) {
      queueMicrotask(() => { openSlugNow(pending); });
    }
  }

  function openSlugNow(slug) {
    const want = String(slug || '').trim();
    if (!want) return;
    const found = creations.find((c) => c.slug === want || String(c.id) === want);
    if (found) void selectCreation(found);
    else void init(want);
  }

  /** 她 / 外壳要换一件：小工具正操作中则寄存（ref） */
  function openSlugGuarded(slug) {
    const want = String(slug || '').trim();
    if (!want) return false;
    if (want === currentSlugKey()) return true;
    if (isUsingSandbox()) {
      pendingOpenSlug = want;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkSancPendingOpen = want;
      }
      return false;
    }
    openSlugNow(want);
    return true;
  }

  const onAppearanceChange = () => {
    if (!activeDetail || !sandboxFrame.contentWindow) return;
    try {
      sandboxFrame.contentWindow.postMessage(
        { type: 'hk-creation-theme', css: getCreationThemeCss(getResolvedSpaceAppearance()) },
        '*',
      );
    } catch { /* ignore */ }
  };
  window.addEventListener('hk-space-appearance-change', onAppearanceChange);

  init(initialSlug);

  return {
    root,
    refreshThoughts,
    syncQuiet() { return onResourceChange({ detail: { collection: 'sanctuary' } }); },
    refresh() { return init(activeDetail?.slug || initialSlug); },
    openSlug: openSlugGuarded,
    getTalkContext() {
      if (nativeKit?.getContext()) return nativeKit.getContext();
      if (activeDetail?.slug) {
        return {
          area: '自留地',
          title: activeDetail.title || activeDetail.slug,
          context: `当前正在看自留地作品 slug=${activeDetail.slug}「${activeDetail.title || ''}」`,
          scope: { area: 'sanctuary', object: `slug:${activeDetail.slug}` },
        };
      }
      return { area: '自留地', title: '自留地', scope: { area: 'sanctuary', object: '' } };
    },
    /** 说话栏起来：丢掉切作品寄存（小工具仍开着，不替他关）（ref） */
    hushForConverse() {
      if (!pendingOpenSlug) return false;
      pendingOpenSlug = '';
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkSancPendingOpen = '';
      }
      return true;
    },
    dispose() {
      disposed = true;
      nativeKit?.dispose();
      pendingOpenSlug = '';
      forceHoldOpen = false;
      window.removeEventListener('message', onWindowMessage);
      window.removeEventListener('focusin', resumeRefresh);
      window.removeEventListener('resize', onHostResize);
      window.removeEventListener('hakoniwa:resource-changed', onResourceChange);
      window.removeEventListener('hk-space-appearance-change', onAppearanceChange);
    },
  };
}
