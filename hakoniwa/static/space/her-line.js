// 台面左下角她先开口的那一句（计划阶段 2.3；用户 11-16 在两版设计稿里选了「A 左下角」，年轮 ref）。
// 她先开口、他还没看的话，挂在气泡平时出现的位置：她的小头像、她那段话的第一句、「看看」「晚点」。
// say.her_line 只按可提示的未读核对，不再设三小时冷却。离开台面、呼出聊天栏或两分钟到点只收起，不记拒绝。
// 另一端明确反馈或连接恢复时重新核对，不把未读数等同于本人已读。
import { el } from '../lib.js';

const AVATAR = '/static/icon.svg';
const SHOW_MS = 120000;

const post = (fetchImpl, path, body, keepalive = false) => fetchImpl(path, {
  method: 'POST', credentials: 'same-origin', keepalive,
  headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body || {}),
});

/**
 * @param {object} o host：挂在哪个节点下；canShow()：现在能不能挂（在台面、页面看得见、对话栏没呼出）；
 *   onOpen(threadId)：点「看看」进那段对话
 */
export function createHerLine({ host, canShow, onOpen, fetchImpl = (...a) => fetch(...a) }) {
  let node = null;
  let offer = null;
  let timer = null;
  let asking = null, feedbackPending = false;
  let stale = false, look = null, caption = null;

  function setStale(value) {
    stale = value;
    // 保留键盘焦点；aria-disabled 还需要在点击处拦截。
    look?.setAttribute('aria-disabled', String(value));
    look?.setAttribute('title', value ? '重新核实后可以查看' : '');
  }

  const settle = (outcome, action = '') => {
    const id = stale ? null : offer?.id;
    clear();
    if (id) post(fetchImpl, `/api/offers/${id}`, { outcome, action }, true).catch(() => {});
  };
  function clear() {
    asking = null;
    feedbackPending = false;
    stale = false;
    clearTimeout(timer);
    timer = null;
    offer = look = caption = null;
    node?.remove();
    node = null;
  }
  function show(o) {
    offer = o;
    look = el('button', { type: 'button', class: 'sp-her-line-btn is-primary', onclick: () => {
      if (stale) return;
      const tid = offer?.thread_id;
      settle('adopted', 'say.open');
      if (Number.isInteger(tid)) onOpen(tid);
    } }, '看看');
    const later = el('button', { type: 'button', class: 'sp-her-line-btn', onclick: () => settle('rejected', 'say.later') }, '晚点');
    caption = el('p', { class: 'sp-her-line-text' }, o.line);
    node = el('aside', { class: 'sp-her-line', role: 'status', 'aria-label': '箱庭新消息' },
      el('img', { class: 'sp-her-line-face', src: AVATAR, alt: '', width: 34, height: 34, decoding: 'async' }),
      el('div', { class: 'sp-her-line-body' },
        el('div', { class: 'sp-her-line-who' }, '箱庭'),
        caption,
        el('div', { class: 'sp-her-line-acts' }, look, later)));
    host.append(node);
    // 到点自动收起只清理展示，不上报伪造的 ignored 负面信号
    timer = setTimeout(() => clear(), SHOW_MS);
  }
  async function check() {
    if ((node && !stale) || asking || !canShow()) return;
    const request = Symbol();
    asking = request;
    try {
      const r = await post(fetchImpl, '/api/say/her', {});
      if (!r.ok) return;
      const o = (await r.json()).offer;
      if (asking !== request || !canShow() || o === undefined) return;
      if (!o) return clear();
      if (!node) return show(o);
      if (offer.thread_id !== o.thread_id || offer.line !== o.line) {
        caption.textContent = o.line;
        clearTimeout(timer);
        timer = setTimeout(clear, SHOW_MS);
      }
      offer = o;
      setStale(false);
    } catch { /* 网络断了：下次再问 */ } finally {
      if (asking === request) asking = null;
    }
  }
  // 断线和后台期间另一端可能已经处理。沿用壳子恢复时的检查，失败不抹掉旧提示。
  function invalidate({ feedback = false } = {}) {
    if (feedback && (node || asking)) feedbackPending = true;
    asking = null;
    if (node) setStale(true);
  }
  // 反馈事件不带消息身份。只核对本来已挂着或在途的提示，不能凭反馈弹一条新的。
  function takeFeedbackRefresh() {
    const pending = feedbackPending;
    feedbackPending = false;
    return pending;
  }
  return { check, hide: clear, invalidate, takeFeedbackRefresh, get shown() { return Boolean(node); } };
}

// 2026-11-16 先放在 ?try=her-line 的地址，线上验过后默认打开。
