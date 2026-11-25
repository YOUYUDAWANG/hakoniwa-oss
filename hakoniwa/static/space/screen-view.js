// 新空间 · 助手的屏幕（2026-11-15）：看她电脑上那块屏幕，需要时接手，用完交还。后端是 /api/nijika/screen*（hakoniwa/nijika_screen.py）。
// 设计说明：「我就是给助手配的电脑呀」「就按保留老桌面接进箱庭做 然后他们如果有成熟的做法的话 就抄他们成熟的做法 不要自己造轮子」，
// 随后「那就用这个Hermes的自带屏幕看一看」。屏幕、接管时挡住她的操作、一次性票据都是 Hermes 自带的；画面用 noVNC（和 Hermes 桌面端同一版）。
// 先放在不挂导航的地址 #/space/screen 上线；用户当天看过后说「挂进导航」，入口在顶栏自留地旁边。
// 样子照「沉进去」那一类（音栖正在播放、箱庭新空间）：画面本身是主角，没有卡片；底下只浮一颗胶囊，里面是现在谁在操作和一个按钮。
// 这一页不自己判断状态：谁在控制、屏幕开没开、连不连得上，都照接口说的显示；读不到就写读不到（后端规范第 1 条）。
import { api, el, post, toast } from '../lib.js';

// 服务端只给静态 import 加版本号；动态 import 和样式要自己带上，不然部署后拿到旧缓存。noVNC 内部的相对 import 由服务端加同一个版本号。
const VERSION = new URL(import.meta.url).search || '';
const CSS_HREF = `/static/space/space-screen.css${VERSION}`;
const TICK_MS = 1000;                // 每秒看一眼这一页还在不在（不发请求）：离开了就马上断开画面，控制权立刻回到她手里
const STATUS_EVERY_TICKS = 5;        // 每 5 秒对一次「现在谁在操作」
const RECONNECT_MS = [600, 1500, 4000];   // 画面断了以后重连几次，都不行就照实说连不上

let rfbModule = null;
function loadRfb() {
  rfbModule ||= import(`../vendor/novnc/core/rfb.js${VERSION}`).catch((err) => { rfbModule = null; throw err; });
  return rfbModule;
}

function loadStyles() {
  let link = document.querySelector('link[data-hk-screen-css]');
  if (link?.sheet) return Promise.resolve();
  const fresh = !link;
  if (fresh) link = el('link', { rel: 'stylesheet', href: CSS_HREF, 'data-hk-screen-css': '1' });
  return new Promise((resolve, reject) => {
    link.addEventListener('load', () => resolve(), { once: true });
    link.addEventListener('error', () => { link.remove(); reject(new Error('样式没取到')); }, { once: true });
    if (fresh) document.head.append(link);
  });
}

export function createScreenView() {
  const canvasHost = el('div', { class: 'scr-canvas' });
  const note = el('p', { class: 'scr-note', role: 'status' });
  const who = el('span', { class: 'scr-who' });
  const act = el('button', { type: 'button', class: 'scr-act', onclick: () => onAct() });
  const abortBtn = el('button', { type: 'button', class: 'scr-act is-subtle', hidden: true, onclick: () => onAbortLogin() }, '登不了，先取消');
  const bar = el('div', { class: 'scr-bar' }, who, act, abortBtn);
  const root = el('section', { class: 'sp-screen', 'aria-label': '远程屏幕' }, canvasHost, note, bar);

  let rfb = null;
  let viewerId = '';
  let mine = false;          // 现在是不是我在操作
  let elsewhere = false;     // 有人接手着，但不是这个窗口（另一个窗口，或者上次关标签页时没来得及交还）
  let loginWait = null;      // 存在待完成的登录协助（{ site, at }）时，区分「登好了，交还继续」与「登不了，先取消」
  let state = 'idle';        // idle / loading / off / watching / unreachable / unconfigured / viewer
  let disposed = false;
  let timer = 0;
  let attempt = 0;
  let busy = false;
  let closingOnPurpose = false;
  let ticks = 0;

  function paint(next, detail = '') {
    state = next;
    root.dataset.state = next;
    root.dataset.mine = mine ? '1' : '0';
    const showCanvas = next === 'watching';
    canvasHost.hidden = !showCanvas;
    const words = {
      loading: '正在连接远程屏幕…',
      off: '远程屏幕当前关闭',
      unreachable: '连不上远程主机',
      unconfigured: '尚未配置远程主机连接',
      viewer: '只读模式无法查看远程屏幕',
    }[next] || '';
    note.textContent = words;
    note.hidden = !words;
    if (detail && next === 'unreachable') note.title = detail;
    const hasLogin = Boolean(loginWait && loginWait.site);
    const controlled = mine || elsewhere;
    who.textContent = next === 'watching'
      ? (mine
          ? (hasLogin ? `你在操作 · 登录 ${loginWait.site}` : '你在操作')
          : elsewhere
            ? '另一个窗口在操作'
            : (hasLogin ? `待登录 ${loginWait.site}` : '远程端操作中'))
      : '';
    const label = {
      off: '打开屏幕',
      unreachable: '再试一次',
      watching: controlled ? (hasLogin ? '登好了，交还继续' : '交还控制') : '接手',
    }[next] || '';
    act.textContent = label;
    act.hidden = !label;
    act.disabled = busy;
    act.classList.toggle('is-primary', next === 'watching' && mine);
    abortBtn.hidden = !(next === 'watching' && hasLogin);
    abortBtn.disabled = busy;
    bar.hidden = !label;
    if (rfb) rfb.viewOnly = !mine;
  }

  function dropRfb() {
    if (!rfb) return;
    closingOnPurpose = true;
    try { rfb.disconnect(); } catch { /* 已经断了 */ }
    rfb = null;
    canvasHost.replaceChildren();
  }

  async function connect() {
    if (disposed) return;
    paint('loading');
    let ob;
    try {
      ob = await post('/api/nijika/screen/observe', { viewer_id: viewerId });
    } catch (err) {
      if (disposed) return;
      if (err?.status === 403) return paint('viewer');
      if (err?.status === 409) {
        // 她那边照实拒绝了：多半是屏幕关着。问一下状态再说，不猜。
        const st = await api('/api/nijika/screen').catch(() => null);
        if (disposed) return;
        if (st?.reachable && st.running === false) return paint('off');
      }
      return paint('unreachable', err?.message || '');
    }
    if (disposed) return;
    viewerId = ob.viewer_id || '';
    mine = Boolean(ob.lease?.mine);
    elsewhere = !mine && ob.lease?.holder === 'human';
    loginWait = ob.login_wait || null;
    let RFB;
    try {
      [{ default: RFB }] = await Promise.all([loadRfb(), loadStyles()]);
    } catch {
      return paint('unreachable', '查看器没加载出来');
    }
    if (disposed) return;
    dropRfb();
    closingOnPurpose = false;
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${scheme}//${location.host}${ob.ws_path}?display_ticket=${encodeURIComponent(ob.ticket)}`;
    const mineRfb = new RFB(canvasHost, url, {});
    rfb = mineRfb;
    mineRfb.scaleViewport = true;      // 画面按这一页的大小等比缩放，不出滚动条
    mineRfb.resizeSession = false;     // 不改她那块屏幕的分辨率
    mineRfb.focusOnClick = true;
    mineRfb.background = 'transparent';
    mineRfb.viewOnly = !mine;
    mineRfb.addEventListener('connect', () => { if (rfb === mineRfb) { attempt = 0; paint('watching'); } });
    mineRfb.addEventListener('disconnect', () => {
      if (rfb !== mineRfb) return;
      rfb = null;
      canvasHost.replaceChildren();
      if (disposed || closingOnPurpose || !root.isConnected) return;
      // 不是我关的：票据过期、被别的窗口接手、她那边屏幕关了、网络断了。重连几次，接口会照实说是哪一种。
      if (attempt < RECONNECT_MS.length) setTimeout(() => { if (!disposed && root.isConnected) connect(); }, RECONNECT_MS[attempt++]);
      else paint('unreachable');
    });
  }

  async function onAbortLogin() {
    if (busy) return;
    busy = true; act.disabled = true; abortBtn.disabled = true;
    try {
      const payload = (mine && viewerId) ? { viewer_id: viewerId, outcome: 'aborted' } : { force: true, outcome: 'aborted' };
      const out = await post('/api/nijika/screen/release', payload);
      mine = Boolean(out.lease?.mine);
      elsewhere = !mine && out.lease?.holder === 'human';
      loginWait = out.login_wait || null;
      paint('watching');
      toast('已取消本次登录协助，不会让后台继续');
    } catch (err) {
      toast(err?.message || '取消失败，再试一次');
    } finally {
      busy = false; act.disabled = false; abortBtn.disabled = false;
    }
  }

  async function onAct() {
    if (busy) return;
    busy = true; act.disabled = true; abortBtn.disabled = true;
    try {
      if (state === 'off') {
        await post('/api/nijika/screen/start', {});
        attempt = 0;
        await connect();
      } else if (state === 'unreachable') {
        attempt = 0;
        await connect();
      } else if (state === 'watching' && elsewhere) {
        const outcome = loginWait ? 'logged_in' : 'leave';
        const out = await post('/api/nijika/screen/release', { force: true, outcome });   // 别处留下的接管：只有本人进得来，直接交还
        elsewhere = out.lease?.holder === 'human';
        loginWait = out.login_wait || null;
        paint('watching');
      } else if (state === 'watching' && !mine) {
        const out = await post('/api/nijika/screen/take', { viewer_id: viewerId });
        mine = Boolean(out.lease?.mine);
        loginWait = out.login_wait ?? loginWait;
        paint('watching');
        rfb?.focus();
      } else if (state === 'watching' && mine) {
        const outcome = loginWait ? 'logged_in' : 'leave';
        const out = await post('/api/nijika/screen/release', { viewer_id: viewerId, outcome });
        mine = Boolean(out.lease?.mine);
        loginWait = out.login_wait || null;
        paint('watching');
        if (out.resumed) toast('已通知助手继续处理');
      }
    } catch (err) {
      if (err?.status === 410) {
        // 后端和她那边的连接重连过，手里的身份作废了。交还照样要成：强制交还，再重新连一次。
        if (mine) { try { await post('/api/nijika/screen/release', { force: true, outcome: 'leave' }); mine = false; } catch { /* 下面重连后照实显示 */ } }
        viewerId = '';
        await connect();
      } else {
        toast(err?.message || '没成，再试一次');
      }
    } finally {
      busy = false; act.disabled = false; abortBtn.disabled = false;
    }
  }

  // 看着这一页时定时对一下谁在操作（别的窗口接手了、她那边被强制交还了）；离开这一页就断开画面，Hermes 会把控制权还给她。
  async function tick() {
    if (disposed) return;
    if (!root.isConnected || document.hidden) { stop(); return; }
    if (state !== 'watching' || (++ticks % STATUS_EVERY_TICKS)) return;
    try {
      const st = await api(`/api/nijika/screen?viewer_id=${encodeURIComponent(viewerId)}`);
      if (disposed || state !== 'watching') return;
      if (st.reachable && st.running) {
        const now = Boolean(st.lease?.mine);
        const other = !now && st.lease?.holder === 'human';
        const lwSite = st.login_wait?.site || '';
        const prevSite = loginWait?.site || '';
        if (now !== mine || other !== elsewhere || lwSite !== prevSite) {
          mine = now; elsewhere = other; loginWait = st.login_wait || null; paint('watching');
        }
      }
    } catch { /* 这一下没读到：不改画面上的说法，下一轮再读 */ }
  }

  function stop() {
    clearInterval(timer); timer = 0;
    // 切走或离开页面只释放控制权（outcome=leave），绝不误发「他登好了」唤醒后台。
    if (mine && viewerId) post('/api/nijika/screen/release', { viewer_id: viewerId, outcome: 'leave' }).catch(() => {});
    dropRfb();
    mine = false;
    elsewhere = false;
    state = 'idle';
  }

  function start() {
    if (disposed) return;
    if (!timer) timer = setInterval(tick, TICK_MS);
    if (state === 'idle') { attempt = 0; connect(); }
  }

  const onVisible = () => { if (!document.hidden && root.isConnected) start(); };
  document.addEventListener('visibilitychange', onVisible);
  // 关标签页、刷新：页面马上就没了，用 keepalive 仅释放租约（outcome=leave），不误触发登录完成。
  const onPageHide = () => {
    if (!mine || !viewerId) return;
    fetch('/api/nijika/screen/release', { method: 'POST', keepalive: true, credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ viewer_id: viewerId, outcome: 'leave' }) }).catch(() => {});
  };
  window.addEventListener('pagehide', onPageHide);

  return {
    root,
    reveal() { loadStyles().catch(() => {}); start(); },
    refresh() { tick(); },
    focus() { rfb?.focus(); },
    isBusy: () => mine,     // 我正在操作她的屏幕时，壳别抢键盘
    dispose() { disposed = true; document.removeEventListener('visibilitychange', onVisible); window.removeEventListener('pagehide', onPageHide); stop(); },
  };
}
