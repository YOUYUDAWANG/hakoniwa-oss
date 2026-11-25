// 气泡 ↔ 整页对话的交接（2026-11-22，需求说明：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）。
// 两个入口照旧分开（用户 「用入口来区分形态吧 不要强行融合」），这里只管它们之间怎么接：
// - 气泡栏「整页」：把这段对话放大——收起就地栏，进整页对话，打开气泡正接着的那一段；按返回回到原来那一页时，气泡接着摆出同一段。
// - 她先开口挂在左下角的那一句点「看看」：在气泡里展开、直接能回，不跳去整页对话。
// - 点「整页」带一下放大的过渡：对话这一栏从气泡所在的左下角长出来（用户 2026-11-22：「可以加一个过渡动画」，年轮 ；
//   之前放在 ?try=zoom 试用）。气泡的底同一天选了「去掉卡片、字浮在画上」（样式在 space-talk.css）。
// 从 space-shell.js 拆出来的（那个文件只许变短）。

/**
 * @param omni          气泡（omni-converse.js）
 * @param sceneDraft    气泡里正在打的那份草稿；conversationDraft 是整页对话那份
 * @param getPosture    现在在哪一页
 * @param switchPosture 切页
 * @param summonChat    呼出 / 收起气泡
 * @param getAsk        整页对话（ask-view.js 的实例，还没进过那一页时是 null）
 * @param refreshUnread 重新数一遍未读（在气泡里看过她先开口的那段以后，顶栏的点要跟着灭）
 */
export function createBubbleHandoff({ omni, sceneDraft, conversationDraft, getPosture, switchPosture, summonChat, getAsk, refreshUnread }) {
  let back = null;   // 从气泡点「整页」进的对话页：记着原来那一页

  /** 在气泡里打开一段对话：摆上最后几句，直接能回，不离开眼前这一页 */
  function openInBubble(id) {
    summonChat(true);
    void Promise.resolve(omni.openThread?.(id)).then(() => refreshUnread?.());
  }

  return {
    openInBubble,
    /** 气泡栏「整页」。气泡里正在打的字和已上传的附件无缝带到整页输入框，不再让用户重传。 */
    toPage() {
      const current = { ...sceneDraft.state, files: [...(sceneDraft.state.files || [])] };
      conversationDraft.update(current);
      sceneDraft.update({ text: '', files: [], notes: [] });
      const from = getPosture();
      summonChat(false);
      back = from !== 'talk' ? { from } : null;
      switchPosture('talk');
      const ask = getAsk();
      // 对话这一栏从气泡那一角长出来。第一次进对话页时那一栏要等页面加载完才有，所以这个记号多留一会儿：
      // 那一栏出现时还带着记号就照样放大着进来；动画走完（或两秒后）摘掉，免得之后列表里换一段对话也跟着动
      if (ask?.root) {
        const node = ask.root;
        const done = (e) => {
          if (e && e.animationName !== 'spAskFromBubble') return;
          node.classList.remove('is-from-bubble');
          node.removeEventListener('animationend', done);
          clearTimeout(timer);
        };
        const timer = setTimeout(done, 2000);
        node.classList.add('is-from-bubble');
        node.addEventListener('animationend', done);
      }
      if (Number.isInteger(current.chatThread)) ask?.openThread?.(current.chatThread);
      else ask?.openRoot?.(null);
    },
    /** 壳每次真的换了页都告诉这里。从气泡放大进来的对话页按返回退回原来那一页：气泡接着摆出对话页刚才开着的那一段。
     *  viaBack：这一下是按返回 / 浏览器后退来的（自己点导航去别处不算）；herPending：她有东西等着在这一页放出来，让给她，不抢。 */
    switched(from, next, viaBack, herPending) {
      const was = back;
      if (from === 'talk' || next !== 'talk') back = null;
      if (!was || from !== 'talk' || next !== was.from || !viaBack || herPending) return;
      const tid = getAsk()?.currentThread?.();
      setTimeout(() => {
        if (getPosture() !== was.from || document.querySelector('dialog[open]')) return;
        if (Number.isInteger(tid)) openInBubble(tid);
        else summonChat(true);
      }, 0);
    },
  };
}
