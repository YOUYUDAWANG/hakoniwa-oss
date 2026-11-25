// 台面左下角她先开口的那一句（计划阶段 2.3；用户 11-16 在两版设计稿里选了「A 左下角」，年轮 ）。
// 她先开口、他还没看的话，挂在气泡平时出现的位置：她的小头像、她那段话的第一句、「看看」「晚点」。
// 挂不挂由服务端定（hakoniwa/say.py 的 her_line：三小时内不重复、看过以后她没说新的就不再说、连着三次没人理停一周、
// 同一时间只挂一句）。这里只管：在台面、页面看得见、对话栏没呼出时才去问；对话栏一呼出、离开台面就收起；
// 挂两分钟没人理就收起，记一次没人理（和旧桌面的角落一句一样）。字浮在壁纸上，没有底和框（样板 4）。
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
  let asking = false;

  const settle = (outcome, action = '') => {
    const id = offer?.id;
    clear();
    if (id) post(fetchImpl, `/api/offers/${id}`, { outcome, action }, true).catch(() => {});
  };
  function clear() {
    clearTimeout(timer);
    timer = null;
    offer = null;
    node?.remove();
    node = null;
  }
  function show(o) {
    offer = o;
    const look = el('button', { type: 'button', class: 'sp-her-line-btn is-primary', onclick: () => {
      const tid = offer?.thread_id;
      settle('adopted', 'say.open');
      if (Number.isInteger(tid)) onOpen(tid);
    } }, '看看');
    const later = el('button', { type: 'button', class: 'sp-her-line-btn', onclick: () => settle('rejected', 'say.later') }, '晚点');
    node = el('aside', { class: 'sp-her-line', role: 'status', 'aria-label': '箱庭新消息' },
      el('img', { class: 'sp-her-line-face', src: AVATAR, alt: '', width: 34, height: 34, decoding: 'async' }),
      el('div', { class: 'sp-her-line-body' },
        el('div', { class: 'sp-her-line-who' }, '箱庭'),
        el('p', { class: 'sp-her-line-text' }, o.line),
        el('div', { class: 'sp-her-line-acts' }, look, later)));
    host.append(node);
    // 到点自动收起只清理展示，不上报伪造的 ignored 负面信号
    timer = setTimeout(() => clear(), SHOW_MS);
  }
  async function check() {
    if (node || asking || !canShow()) return;
    asking = true;
    try {
      const r = await post(fetchImpl, '/api/say/her', {});
      if (!r.ok) return;
      const o = (await r.json()).offer;
      if (!o || node || !canShow()) return;   // 问的这一下他走开了：不挂；服务端那条出现十分钟后按没回音算
      show(o);
    } catch { /* 网络断了：下次再问 */ } finally { asking = false; }
  }
  // 他呼出对话栏、离开台面：收起来，不算他没理（这一句还在对话里，顶栏的未读点也还在）
  function hide() { if (node) { clearTimeout(timer); timer = null; node.remove(); node = null; offer = null; } }
  return { check, hide, get shown() { return Boolean(node); } };
}

// 2026-11-16 先放在 ?try=her-line 的地址，线上验过后默认打开。
