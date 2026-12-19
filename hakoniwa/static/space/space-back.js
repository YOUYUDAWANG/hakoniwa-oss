// 新空间「回到上一层」（2026-11-14）。
// 设计约定：「我希望esc键可以退出到上一层」「全局都想要有」。
// 页面之间是切换，不是叠层。这里只记「从哪一页进来」，不写浏览器历史，也不改地址。
// 已经在台面，或没有更早的一页时，不再往回走。

const NON_TEXT_INPUT = new Set([
  'button', 'checkbox', 'color', 'file', 'hidden', 'image', 'radio', 'range', 'reset', 'submit',
]);

/** 焦点在输入框、文本区、可编辑元素里时，退栈键不换页。 */
/** 中日文输入法正在组字（含 Safari/旧内核 keyCode 229） */
export function isImeEvent(e) {
  return Boolean(e && (e.isComposing || e.keyCode === 229));
}

export function isBareEscape(e) {
  return e.key === 'Escape' && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey;
}

export function isFullscreenEscape(e) {
  return isBareEscape(e) && Boolean(document.fullscreenElement || document.webkitFullscreenElement
    || document.documentElement.classList.contains('hk-space-fullscreen'));
}

export function isTypingTarget(el) {
  if (!el) return false;
  const tag = String(el.tagName || '').toLowerCase();
  if (tag === 'textarea' || el.isContentEditable) return true;
  if (el.getAttribute?.('role') === 'textbox' || el.closest?.('[contenteditable="true"], [contenteditable=""], [role="textbox"]')) return true;
  if (tag === 'select') return true;
  if (tag !== 'input') return false;
  const type = String(el.type || 'text').toLowerCase();
  return !NON_TEXT_INPUT.has(type);
}

/**
 * 正在打字或 IME 组字时，页面快捷键让路。
 * 同时看 event.target 与 activeElement：组字选词时 target 偶发不是输入框。
 */
export function keysShouldYieldToTyping(e) {
  if (!e) return false;
  if (isImeEvent(e)) return true;
  const active = typeof document !== 'undefined' ? document.activeElement : null;
  return isTypingTarget(e.target) || isTypingTarget(active);
}

/**
 * 用户主动切到另一页时记下从哪来。
 * 回到台面就清空：台面上再按退栈键不做事。record 为 false 时只处理「落到台面」，不新压一页（按键退回用）。
 */
export function notePostureChange(stack, from, to, record = true) {
  const prev = Array.isArray(stack) ? stack : [];
  if (!to || from === to) return prev.slice();
  if (to === 'desk') return [];
  if (!record) return prev.slice();
  return [...prev, from];
}

/** 没有弹出层时退一页。台面或历史空了就停住。 */
export function retreatPosture(stack, current) {
  const prev = Array.isArray(stack) ? stack : [];
  if (current === 'desk' || prev.length === 0) return { stack: prev.slice(), next: null };
  return { stack: prev.slice(0, -1), next: prev[prev.length - 1] };
}

/**
 * 这一下退栈键先碰到哪一层。顺序就是从最上面往下：
 * 改键捕获 → 对话框 → 音乐小组件 → 歌曲菜单 → 说话栏里的记录 → 说话栏 → 正在输入 → 看图鉴赏 → 听歌页自己的层 → 上一页。
 * 看图鉴赏（点开的那张图）由看图页报 galleryLayer：2026-11-16 用户「点进了一张图片之后 就没法回到原来的视图了」，
 * 从别的页进看图、点开一张按 Esc，原来先退的是「上一页」，直接回了台面。
 * 听歌页自己的层（校准、右栏、曲库回清爽）由页面报 musicLayer，这里不拆开。
 */
export function chooseBackStep(state = {}) {
  if (state.capturing) return 'capture';
  if (state.dialog) return 'dialog';
  if (state.popover) return 'popover';
  if (state.menu) return 'menu';
  if (state.drawer) return 'drawer';
  if (state.speak) return 'speak';
  if (state.typing) return 'typing';
  if (state.galleryLayer) return 'gallery';
  if (state.musicLayer) return 'music';
  if (state.pageLayer) return 'page';
  if (state.current === 'desk' || (!state.stack?.length && !state.parent)) return 'none';
  return 'retreat';
}
