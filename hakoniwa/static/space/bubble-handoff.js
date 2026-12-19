// 气泡 ↔ 整页对话的交接（2026-11-22，需求：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）。
// 两个入口照旧分开（用户 ref「用入口来区分形态吧 不要强行融合」），这里只管它们之间怎么接：
// - 气泡栏「整页」：把这段对话放大——收起就地栏，进整页对话，打开气泡正接着的那一段；按返回回到原来那一页时，气泡接着摆出同一段。
// - 她先开口挂在左下角的那一句点「看看」：在气泡里展开、直接能回，不跳去整页对话。
// - 点「整页」带一下放大的过渡：对话这一栏从气泡所在的左下角长出来（用户 2026-11-22：「可以加一个过渡动画」，年轮 ref；
//   之前放在 ?try=zoom 试用）。气泡的底同一天选了「去掉卡片、字浮在画上」（样式在 space-talk.css）。
// 从 space-shell.js 拆出来的（那个文件只许变短）。

import { toast } from '../lib.js';

// 整页可能尚未挂载；与 frontend/src/ask.tsx 的 draftKeyOf、readDrafts 保持一致，不复制内容、不合并两份未发文字。
function pageHasDraft(ask, thread) {
  if (ask?.currentThread?.() === thread &&
      (ask.root?.querySelector('.ask-input')?.value || ask.root?.querySelector('.ask-draft'))) return true;
  try {
    const key = thread == null ? 'new' : 't' + thread;
    const drafts = JSON.parse(localStorage.getItem('hk.ask.drafts') || '[]');
    return Array.isArray(drafts) && drafts.some(row => Array.isArray(row) && row[0] === key && typeof row[1] === 'string' && row[1].trim());
  } catch { return false; }
}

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
    // 卡片引用不是气泡草稿交接；不读走任何一边的文字或附件。
    async continueCard(thread, card) {
      const ask = getAsk(), current = ask?.currentThread?.();
      const drafting = ({state}) => state.text || state.files?.length || state.uploading;
      if (drafting(sceneDraft) || drafting(conversationDraft) || conversationDraft.state.scope ||
          (ask && current !== thread && (pageHasDraft(ask, current) || ask.root?.querySelector('.ask-tray')))) {
        toast('还有未发的草稿，先处理草稿再接着聊');
        return;
      }
      back = null;
      await switchPosture('talk');
      if (getPosture() === 'talk') await getAsk()?.continueCard?.(thread, card);
    },
    /** 气泡栏「整页」。气泡里正在打的字、已上传附件以及当前这一段（或「新的一段」）无缝带到整页，不再重传、串段或重启回复。 */
    toPage() {
      // Upload completion mutates the bubble draft, not the copy handed to the full page.
      if (sceneDraft.state.uploading > 0) return false;
      const current = { ...sceneDraft.state, files: [...(sceneDraft.state.files || [])] };
      const isFresh = Boolean(omni.isFreshNext?.());
      const targetThread = isFresh ? null : (Number.isInteger(omni.thread?.()) ? omni.thread() : current.chatThread);
      const separate = pageHasDraft(getAsk(), targetThread);
      if (!separate) {
        conversationDraft.update({ ...current, chatThread: targetThread });
        sceneDraft.update({ text: '', files: [], notes: [] });
      } else if (current.text || current.files.length) {
        toast('整页已有草稿，气泡里的内容留在原处');
      }
      const from = getPosture();
      summonChat(false);
      const itemKey = current.scope?.area === 'desk' && current.focus?.kind === 'butler_item' ? current.scope.object : null;
      const sourceAreas = ['mail', 'music', 'books'];  // 与 ask.tsx 的 takeComposerDraft 对齐。
      // 空稿去掉引用后才到整页写字，回来也不能自动带回原来的书或歌。
      const fromSource = sourceAreas.includes(current.scope?.area) || omni.hasRemovedSource?.()
        || (!current.scope && sourceAreas.includes(from) && Boolean(current.text || current.files.length));
      back = from !== 'talk' ? { from, separate, targetThread, itemKey, fromSource, scope: current.scope } : null;
      const applyAsk = () => {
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
        if (separate && ask?.currentThread?.() === targetThread) return;
        if (Number.isInteger(targetThread)) ask?.openThread?.(targetThread);
        else ask?.openRoot?.(null, { forceBlank: isFresh });
      };
      const ready = switchPosture('talk');
      if (ready && typeof ready.then === 'function') void ready.then(applyAsk);
      else applyAsk();
    },
    /** 壳每次真的换了页都告诉这里：
     *  1) 只要离开整页对话，立刻把全屏当前这一段同步给气泡（清掉 60 秒缓存，下一次任意页面呼出都能无缝接住）；
     *  2) 若是从气泡放大进来的对话页按返回退回原页，带回未发送的草稿与附件，并让气泡立刻摆出同一段（含在途流式续接）。 */
    switched(from, next, viaBack, herPending) {
      const was = back;
      if (from === 'talk' || next !== 'talk') back = null;
      const ask = from === 'talk' ? getAsk() : null;
      const tid = ask?.currentThread?.() ?? null;
      const returningToBubble = Boolean(was && from === 'talk' && next === was.from && viaBack && !herPending);
      if (from === 'talk' && next !== 'talk' && !returningToBubble) {
        omni.syncFromPage?.(Number.isInteger(tid) ? tid : null);
      }
      if (!returningToBubble) return;
      const carried = was.separate ? null : ask?.takeDraft?.();
      if (carried?.held) {
        toast('草稿留在整页对话，确认附件后再发送', 'ok', { action: { label: '查看', run: () => switchPosture('talk') } });
        return;
      }
      if (carried && (carried.text || (Array.isArray(carried.files) && carried.files.length))) {
        const item = was.targetThread === tid && was.itemKey && was.itemKey === carried.deskTopic?.scope.object
          ? carried.deskTopic : null;
        sceneDraft.update({
          ...(item ? { scope: item.scope, focus: item.focus, topic: { area: '台面', title: item.focus.title } } : {}),
          text: carried.text || '',
          files: Array.isArray(carried.files) ? [...carried.files] : [],
          notes: [],
        });
        // 返回时可能已打开同名邮件、切到下一首，或从选段退到书架。只有同一段且整页仍保留原引用才带回。
        if (was.fromSource) {
          const source = carried.sourceTopic;
          const retained = was.targetThread === tid && source && was.scope?.area === source.scope.area
            && was.scope.object === source.scope.object;
          omni.restoreSourceTopic(retained ? source : null);
        }
      }
      setTimeout(() => {
        if (getPosture() !== was.from || document.querySelector('dialog[open]')) return;
        if (Number.isInteger(tid)) openInBubble(tid);
        else summonChat(true);
      }, 0);
    },
  };
}
