// Mac 外壳里的原生看图：画面和操作都在外壳那边，网页这边只留一个「代理」。
// 对外壳层（space-shell）和虹夏的看图会话（space-session）来说，它和网页版看图是同一套接口：
// root / reveal / snapshot / command / hasBackLayer …。区别只在内容从哪来：
// - 外壳把「他现在在看什么」报上来（__hkGalleryNative 的 state 事件）→ 这里更新快照、版本号加一、上报所在页面；
// - 虹夏下的指令（下一张、打开某张、收藏、换来源…）从这里转给外壳，等外壳回执再回给会话；
// - 外壳里点「设成壁纸」→ 这里走和网页版一样的挂壁纸回调。
// 没有外壳、或外壳里关掉了原生看图时不走这里，网页版看图照旧。

/** 这一页是不是开在带原生看图的外壳里，而且开关开着 */
export function nativeGalleryOn(win = globalThis.window) {
  try {
    return Boolean(win && win.__hkShell && win.__hkShell.gallery
      && win.__hkShellState && win.__hkShellState.gallery
      && win.webkit && win.webkit.messageHandlers && win.webkit.messageHandlers.hkShell);
  } catch { return false; }
}

const EMPTY = { viewing: false, index: 0, item_id: '', name: '', source: 'pixiv', columns: 0, faved: false };
const COMMAND_TIMEOUT_MS = 4000;

/**
 * @param {{ onPick?: (src: string) => void, onPresenceChange?: (info: {label: string}) => void, onRevision?: () => void,
 *           rememberWallpaper?: (src: string) => void, notify?: (text: string) => void,
 *           win?: any, makeRoot?: () => any }} opts
 */
export function createNativeGalleryProxy({
  onPick = null, onPresenceChange = null, onRevision = null,
  rememberWallpaper = null, notify = null,
  win = globalThis.window, makeRoot = null,
} = {}) {
  let revision = 0;
  let live = false;
  let state = { ...EMPTY };
  let seq = 0;
  const waiting = new Map();
  const root = makeRoot ? makeRoot() : win.document.createElement('div');
  if (root && root.classList) root.classList.add('sp-gal-native');

  const send = (msg) => {
    try { win.webkit.messageHandlers.hkShell.postMessage({ gallery: msg }); return true; } catch { return false; }
  };
  const snapshot = () => ({ revision, surface: 'gallery', ...state });
  const bump = () => { revision += 1; try { onRevision?.(); } catch { /* 会话没接上也不碍事 */ } };

  // 外壳报上来的事
  win.__hkGalleryNative = (ev) => {
    if (!ev || typeof ev !== 'object') return;
    if (ev.type === 'state') {
      const next = ev.state && typeof ev.state === 'object' ? ev.state : {};
      state = {
        viewing: Boolean(next.viewing),
        index: Number.isInteger(next.index) ? next.index : 0,
        item_id: String(next.item_id ?? ''),
        name: String(next.name ?? ''),
        source: String(next.source || state.source),
        columns: Number(next.columns) || 0,
        faved: Boolean(next.faved),
      };
      bump();
      if (live && typeof onPresenceChange === 'function') onPresenceChange({ label: String(ev.label || '看图') });
    } else if (ev.type === 'result') {
      const done = waiting.get(ev.id);
      if (done) { waiting.delete(ev.id); done({ ok: Boolean(ev.ok), reason: String(ev.reason || '') }); }
    } else if (ev.type === 'wallpaper') {
      const src = String(ev.src || '');
      if (!src) return;
      try { rememberWallpaper?.(src); } catch { /* 记不住也先换上 */ }
      if (typeof onPick === 'function') onPick(src);
      notify?.('已用作背景');
    }
  };

  async function command(action, args = {}, opts = {}) {
    const expected = opts.expectedRevision;
    if (expected != null && expected !== revision) {
      return { ok: false, reason: 'superseded', state: snapshot() };
    }
    const id = ++seq;
    const result = await new Promise((resolve) => {
      waiting.set(id, resolve);
      // 外壳没回执就当没做成，不声称执行了
      setTimeout(() => { if (waiting.delete(id)) resolve({ ok: false, reason: '外壳没有回应' }); }, COMMAND_TIMEOUT_MS);
      if (!send({ action: 'command', id, name: String(action), args: args || {} })) {
        waiting.delete(id);
        resolve({ ok: false, reason: '外壳没有回应' });
      }
    });
    return { ok: result.ok, reason: result.reason, state: snapshot() };
  }

  return {
    root,
    snapshot,
    command,
    native: true,
    holdingDraft: () => false,
    invalidate() { bump(); },
    reveal() {
      live = true;
      let chrome = null;
      try { chrome = win.__hkSpaceShell?.getShellChrome?.() || null; } catch { /* ignore */ }
      send(chrome ? { action: 'open', chrome } : { action: 'open' });
      if (typeof onPresenceChange === 'function') onPresenceChange({ label: '看图' });
    },
    // 关大图、关菜单这些「先退一层」外壳自己接了 Esc，网页这边没有要先关的
    hasBackLayer: () => false,
    dismissBackLayer: () => false,
    hushForConverse: () => false,
    conceal() {
      live = false;
      send({ action: 'close' });
    },
    destroy() {
      live = false;
      send({ action: 'close' });
    },
  };
}

// 外壳的注入脚本看这个记号：网页认得原生看图了，换页就不用它拦
if (typeof window !== 'undefined') window.__hkGalleryNativeProxy = 1;
