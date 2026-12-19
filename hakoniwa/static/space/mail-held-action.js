// 会话列表本地核对：保持原信阅读位置、未发快回与待办归属。
export function requestThreadList(api, {
  held, account, q, tab, fresh, unreadOnly, hasAttachment, domain, grouped, offset, limit,
}) {
  const p = new URLSearchParams();
  p.set('tab', tab || 'todo');
  p.set('account', account || 'all');
  if (q) p.set('q', q);
  if (fresh) p.set('fresh', '1');
  if (unreadOnly) p.set('unread_only', '1');
  if (hasAttachment) p.set('has_attachment', '1');
  if (domain) p.set('domain', domain);
  if (grouped) p.set('grouped', '1');
  if (offset > 0) p.set('offset', String(offset));
  if (limit) p.set('limit', String(limit));
  const path = `/api/mailbox/threads?${p}`;
  if (!held?.action_msg_id || !held.account || !held.thread_key) return api(path);
  // 只随同源列表请求核对，不让原信、账号和会话编号进入聚合列表 URL。
  const ref = [held.action_msg_id, held.account, held.thread_key].map(encodeURIComponent).join('|');
  return api(path, { mode: 'same-origin', redirect: 'error', headers: { 'X-Hakoniwa-Held-Action': ref } });
}

export function applyHeldAction(nextBox, held, currentDetail, readPane) {
  // 只撤回确切原信的旧待办，不重建正文或快回；迟到包不能碰后来打开的信。
  if (nextBox.held_action_done === true && held?.action_msg_id && currentDetail?.thread === held) {
    readPane.querySelector('.sp-mail-state-bar.is-action')?.remove();
    readPane.querySelector('.sp-mail-summary-due')?.remove();
    held.action_msg_id = '';
    held.action = '';
    held.due = null;
  }
}
