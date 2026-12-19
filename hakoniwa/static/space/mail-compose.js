// 箱庭主力邮箱 · 完整写信、转发、全回、附件上传、联系人补全、自动草稿与 10 秒撤回发送（mail-compose.js）

import { api, confirmDialog, el, toast } from '../lib.js';
import { isFixtureMode } from './space-api.js';

const LOCAL_DRAFT_KEY = 'hk-mail-autosave-draft-v1';
const MAX_ATT_BYTES = 15 * 1024 * 1024;
const MAX_TOTAL_ATT_BYTES = 25 * 1024 * 1024;
const MAX_ATT_COUNT = 10;

function fmtBytes(n) {
  const sz = Number(n || 0);
  if (sz >= 1024 * 1024) return `${(sz / (1024 * 1024)).toFixed(1)} MB`;
  if (sz >= 1024) return `${Math.max(1, Math.round(sz / 1024))} KB`;
  return `${sz} B`;
}

async function fetchContacts(q) {
  if (isFixtureMode()) {
    return [
      { name: 'Alice', email: 'alice@example.com', source: 'people' },
      { name: 'Mercari Support', email: 'support@example.com', source: 'mail' },
    ].filter((x) => !q || x.email.includes(q.toLowerCase()) || x.name.toLowerCase().includes(q.toLowerCase()));
  }
  const res = await api(`/api/mailbox/contacts?q=${encodeURIComponent(q || '')}&limit=10`);
  return res?.items || [];
}

function uploadAttachmentFile(file, { onProgress } = {}) {
  if (isFixtureMode()) {
    return Promise.resolve({
      blob_key: '0'.repeat(64),
      filename: file.name || 'attachment',
      mime: file.type || 'application/octet-stream',
      size: file.size || 0,
    });
  }
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/mailbox/outbox/attachments', true);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && typeof onProgress === 'function') {
        onProgress(Math.min(99, Math.round((ev.loaded / ev.total) * 100)));
      }
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || '{}'); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(data?.detail || `上传失败 (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error('上传网络中断'));
    const fd = new FormData();
    fd.append('file', file, file.name || 'attachment');
    xhr.send(fd);
  });
}

/** 为收件人输入框挂载防抖联系人联想下拉（fixed 浮层防 overflow 裁剪，支持逗号分隔多人） */
function attachContactAutocomplete(input) {
  const drop = el('div', { class: 'sp-mail-ac-drop', hidden: true });
  let timer = null;
  let seq = 0;

  const positionDrop = () => {
    if (drop.hidden) return;
    const rect = input.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom;
    drop.style.left = `${Math.max(8, rect.left)}px`;
    drop.style.width = `${Math.min(window.innerWidth - 16, Math.max(220, rect.width))}px`;
    if (spaceBelow < 180 && rect.top > 200) {
      drop.style.top = '';
      drop.style.bottom = `${window.innerHeight - rect.top + 4}px`;
    } else {
      drop.style.bottom = '';
      drop.style.top = `${rect.bottom + 4}px`;
    }
  };

  const currentToken = () => {
    const parts = String(input.value || '').split(/[,，;；]/);
    return (parts[parts.length - 1] || '').trim();
  };

  const applyChoice = (item) => {
    const parts = String(input.value || '').split(/[,，;；]/);
    parts[parts.length - 1] = ` ${item.email}`;
    input.value = parts.map((s) => s.trim()).filter(Boolean).join(', ') + ', ';
    drop.hidden = true;
    input.focus();
    input.dispatchEvent(new Event('input', { bubbles: true }));
  };

  const refresh = async () => {
    const tok = currentToken();
    const mySeq = ++seq;
    try {
      const items = await fetchContacts(tok);
      if (mySeq !== seq || document.activeElement !== input) return;
      if (!items.length) {
        drop.hidden = true;
        return;
      }
      drop.replaceChildren(...items.map((it) => el('button', {
        type: 'button',
        class: 'sp-mail-ac-item',
        onmousedown: (e) => { e.preventDefault(); applyChoice(it); },
      },
        el('span', { class: 'sp-mail-ac-name' }, it.name || it.email.split('@')[0]),
        el('span', { class: 'sp-mail-ac-addr num' }, it.email),
      )));
      drop.hidden = false;
      positionDrop();
    } catch {
      drop.hidden = true;
    }
  };

  input.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(() => void refresh(), 160);
  });
  input.addEventListener('focus', () => {
    if (currentToken().length >= 1) void refresh();
  });
  input.addEventListener('blur', () => {
    setTimeout(() => { drop.hidden = true; }, 140);
  });
  return drop;
}

/**
 * 构建完整写信/回复/全回/转发面板：
 * 支持密送 BCC、附件拖拽/选文件/粘贴、联系人自动补全、2.5s 防抖自动存草稿、10 秒撤回发送。
 */
export function buildComposerForm({
  to = '', cc = '', bcc = '', subject = '', body = '',
  attachments = [], outbox_id = null, reply_to = '',
  forwardAttachments = [], forwardFromMsgId = '', forwardFromAccount = '',
  title = '写信', sendLabel = '发送',
  account = '', senders = [], lockAccount = false,
  onSend, onCancel, onDraftSaved = null,
}) {
  let draftId = outbox_id || null;
  let attList = Array.isArray(attachments) ? [...attachments] : [];
  let showBcc = Boolean(bcc);
  let saveTimer = null;
  let saveSeq = 0;
  let saveAbort = null;
  let sending = false, closing = false;
  let disposed = false;

  const toIn = el('input', { type: 'text', class: 'sp-mail-input', value: to, placeholder: '收件人，多个用逗号隔开（输入关键词自动联想）', autocomplete: 'off' });
  const ccIn = el('input', { type: 'text', class: 'sp-mail-input', value: cc, placeholder: '抄送（可选）', autocomplete: 'off' });
  const bccIn = el('input', { type: 'text', class: 'sp-mail-input', value: bcc, placeholder: '密送 BCC（仅投递信封，收件人彼此不可见）', autocomplete: 'off' });
  const subIn = el('input', { type: 'text', class: 'sp-mail-input', value: subject, placeholder: '主题', autocomplete: 'off' });
  const bodyIn = el('textarea', { class: 'sp-mail-input sp-mail-compose-body', rows: '11', placeholder: '写正文…（支持直接拖拽或粘贴附件/图片）' });
  bodyIn.value = body;

  const waitChk = el('input', { type: 'checkbox' });
  const undoChk = el('input', { type: 'checkbox', checked: true });
  const statusHint = el('span', { class: 'sp-mail-meta sp-mail-autosave-hint' }, draftId ? '已载入草稿' : '');
  const errMsg = el('p', { class: 'sp-mail-meta sp-mail-compose-err' });

  const fromSel = senders.length > 1
    ? el('select', { class: 'sp-mail-input', 'aria-label': '发件邮箱', disabled: Boolean(lockAccount) },
      ...senders.map((a) => el('option', { value: a.email, selected: a.email === account }, `${a.display_label || a.email} (${a.email})`)))
    : null;

  const bccRow = el('label', { class: 'sp-mail-field sp-mail-ac-wrap', hidden: !showBcc },
    el('span', {}, '密送'), bccIn, attachContactAutocomplete(bccIn));
  const bccToggleBtn = el('button', {
    type: 'button',
    class: 'sp-mail-chip',
    onclick: () => {
      showBcc = !showBcc;
      bccRow.hidden = !showBcc;
      if (showBcc) bccIn.focus();
    },
  }, showBcc ? '隐藏密送' : '+ 密送');

  // 附件列表与上传入口
  const attWrap = el('div', { class: 'sp-mail-compose-atts' });
  const fileIn = el('input', { type: 'file', multiple: true, hidden: true });
  const renderAtts = () => {
    attWrap.replaceChildren(
      ...attList.map((a, idx) => el('span', { class: 'sp-mail-att-chip' },
        el('span', {}, `${a.filename} (${fmtBytes(a.size)})`),
        el('button', {
          type: 'button',
          class: 'sp-mail-att-del',
          'aria-label': '移除附件',
          onclick: () => {
            attList.splice(idx, 1);
            renderAtts();
            scheduleAutoSave();
          },
        }, '×'),
      )),
    );
  };
  renderAtts();

  const handleFiles = async (files) => {
    for (const file of [...(files || [])]) {
      if (!file || disposed) continue;
      if (attList.length >= MAX_ATT_COUNT) { toast(`最多添加 ${MAX_ATT_COUNT} 个附件`, 'error'); break; }
      if ((file.size || 0) > MAX_ATT_BYTES) {
        toast(`附件「${file.name}」超过 15 MB 上限`, 'error');
        continue;
      }
      const curTotal = attList.reduce((sum, a) => sum + Number(a.size || 0), 0);
      if (curTotal + (file.size || 0) > MAX_TOTAL_ATT_BYTES) {
        toast('附件总大小超出 25 MB 上限', 'error');
        break;
      }
      statusHint.textContent = `正在加密上传 ${file.name} (0%)…`;
      try {
        const meta = await uploadAttachmentFile(file, {
          onProgress: (pct) => {
            if (!disposed) statusHint.textContent = `正在加密上传 ${file.name} (${pct}%)…`;
          },
        });
        if (disposed || !form.isConnected) return;
        attList.push(meta);
        renderAtts();
        scheduleAutoSave();
        statusHint.textContent = `已添加附件：${meta.filename}`;
      } catch (err) {
        if (!disposed) statusHint.textContent = '';
        toast(err?.message || '上传附件失败', 'error');
      }
    }
  };
  fileIn.addEventListener('change', () => {
    void handleFiles(fileIn.files);
    fileIn.value = '';
  });

  const snapshot = () => ({
    outbox_id: draftId,
    reply_to,
    to: toIn.value.trim(),
    cc: ccIn.value.trim(),
    bcc: bccIn.value.trim(),
    subject: subIn.value.trim(),
    body: bodyIn.value,
    attachments: [...attList],
    account: fromSel ? fromSel.value : account,
    wait_reply_days: waitChk.checked ? 3 : 0,
    undo_seconds: undoChk.checked ? 10 : 0,
  });

  const draftSig = ({ outbox_id: _id, wait_reply_days: _wait, undo_seconds: _undo, ...content }) => JSON.stringify(content);
  const draftHasContent = (s) => Boolean(s.to || s.cc || s.bcc || s.subject || s.body.trim() || s.attachments.length);
  let savedSig = draftSig(snapshot());
  const isDirty = () => draftSig(snapshot()) !== savedSig;

  // 自动保存草稿（递增请求序号 + AbortController 防发送/关闭竞态 + localStorage 双保险）
  const persistDraft = async () => {
    if (sending || disposed || !form.isConnected) return;
    const s = snapshot();
    if (!draftHasContent(s)) return;
    try { localStorage.setItem(LOCAL_DRAFT_KEY, JSON.stringify({ ...s, saved_at: Date.now() })); } catch { /* ignore */ }
    if (isFixtureMode()) {
      savedSig = draftSig(s);
      statusHint.textContent = '草稿已自动保存';
      return true;
    }
    if (saveAbort) saveAbort.abort();
    const ac = new AbortController();
    saveAbort = ac;
    const mySeq = ++saveSeq;
    try {
      statusHint.textContent = '正在存草稿…';
      const saved = await api('/api/mailbox/drafts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(s),
        signal: ac.signal,
      });
      if (mySeq !== saveSeq || sending || disposed || !form.isConnected) return;
      if (saved?.id) draftId = saved.id;
      savedSig = draftSig(s);
      statusHint.textContent = `草稿已保存 ${new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`;
      if (onDraftSaved) onDraftSaved(saved);
      return true;
    } catch (err) {
      if (err?.name === 'AbortError' || mySeq !== saveSeq || sending || disposed) return;
      if (err?.status === 409) {
        statusHint.textContent = '该草稿已进入发送流程';
        return;
      }
      statusHint.textContent = '已暂存本机浏览器';
    }
  };

  const scheduleAutoSave = () => {
    if (sending || disposed) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => void persistDraft(), 2500);
  };

  for (const inp of [toIn, ccIn, bccIn, subIn, bodyIn]) {
    inp.addEventListener('input', scheduleAutoSave);
  }
  fromSel?.addEventListener('change', scheduleAutoSave);

  // 检查是否可恢复 24 小时内的本机暂存草稿（仅空白新写信时展示）
  let localDraftBar = null;
  if (!outbox_id && !to && !cc && !bcc && !subject && !body && !forwardAttachments?.length) {
    try {
      const raw = localStorage.getItem(LOCAL_DRAFT_KEY);
      const cached = raw ? JSON.parse(raw) : null;
      if (cached && (Date.now() - Number(cached.saved_at || 0)) < 24 * 3600 * 1000 && (cached.to || cached.subject || cached.body)) {
        localDraftBar = el('div', { class: 'sp-mail-local-draft-bar' },
          el('span', {}, `发现上次未发出的本机暂存草稿「${cached.subject || cached.to || '无主题'}」`),
          el('div', { class: 'sp-mail-undo-acts' },
            el('button', {
              type: 'button',
              class: 'sp-mail-chip is-on',
              onclick: () => {
                toIn.value = cached.to || '';
                ccIn.value = cached.cc || '';
                bccIn.value = cached.bcc || '';
                if (cached.bcc) { showBcc = true; bccRow.hidden = false; }
                subIn.value = cached.subject || '';
                bodyIn.value = cached.body || '';
                if (Array.isArray(cached.attachments) && cached.attachments.length) {
                  attList = [...cached.attachments];
                  renderAtts();
                }
                localDraftBar.remove();
                statusHint.textContent = '已恢复本机草稿';
              },
            }, '恢复'),
            el('button', {
              type: 'button',
              class: 'sp-mail-chip',
              onclick: () => {
                try { localStorage.removeItem(LOCAL_DRAFT_KEY); } catch { /* ignore */ }
                localDraftBar.remove();
              },
            }, '忽略'),
          ),
        );
      }
    } catch { /* ignore */ }
  }

  const sendBtn = el('button', { type: 'submit', class: 'sp-mail-btn is-primary' }, sendLabel);
  const saveNowBtn = el('button', {
    type: 'button',
    class: 'sp-mail-btn',
    onclick: () => void persistDraft(),
  }, '存草稿');
  const attachBtn = el('button', {
    type: 'button',
    class: 'sp-mail-btn',
    onclick: () => fileIn.click(),
  }, '+ 附件');

  const safeCancel = async () => {
    if (closing || sending || disposed) return;
    closing = true;
    try {
      if (isDirty()) {
        if (!draftId || !draftHasContent(snapshot())) {
          const prompt = draftId ? '关闭并保留上次保存的草稿？' : '草稿还没保存，确定放弃这封信吗？';
          if (!await confirmDialog(prompt, { confirm: draftId ? '关闭' : '放弃', destructive: !draftId })) return;
        } else {
          clearTimeout(saveTimer);
          const saved = await persistDraft();
          if (sending || disposed || !form.isConnected) return;
          if (!saved) { statusHint.textContent = '草稿没存上，内容仍在编辑器里'; return; }
          if (isDirty()) { statusHint.textContent = '保存时又有新改动，继续编辑即可'; return; }
        }
      }
      clearTimeout(saveTimer);
      disposed = true;
      saveSeq += 1;
      if (saveAbort) saveAbort.abort();
      if (!draftId) {
        try { localStorage.removeItem(LOCAL_DRAFT_KEY); } catch { /* ignore */ }
      }
      onCancel();
    } finally {
      closing = false;
    }
  };

  const form = el('form', {
    class: 'sp-mail-compose',
    onkeydown: (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && !sendBtn.disabled) {
        e.preventDefault();
        form.requestSubmit();
      }
    },
    ondragover: (e) => { e.preventDefault(); form.classList.add('is-dragover'); },
    ondragleave: () => { form.classList.remove('is-dragover'); },
    ondrop: (e) => {
      e.preventDefault();
      form.classList.remove('is-dragover');
      if (e.dataTransfer?.files?.length) void handleFiles(e.dataTransfer.files);
    },
    onpaste: (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) void handleFiles(files);
    },
    onsubmit: async (e) => {
      e.preventDefault();
      clearTimeout(saveTimer);
      errMsg.textContent = '';
      const snap = snapshot();
      if (!snap.to && !snap.cc && !snap.bcc) {
        errMsg.textContent = '请至少填写一个收件人、抄送或密送';
        toIn.focus();
        return;
      }
      sending = true;
      saveSeq += 1;
      if (saveAbort) saveAbort.abort();
      sendBtn.disabled = true;
      sendBtn.textContent = undoChk.checked ? '进入 10 秒发送窗口…' : '正在发送…';
      try {
        await onSend(snap);
        disposed = true;
        try { localStorage.removeItem(LOCAL_DRAFT_KEY); } catch { /* ignore */ }
      } catch (err) {
        sending = false;
        errMsg.textContent = err?.message || '发送失败';
        sendBtn.disabled = false;
        sendBtn.textContent = sendLabel;
      }
    },
  },
    el('div', { class: 'sp-mail-compose-head' },
      el('div', { class: 'sp-mail-compose-title-row' },
        el('h2', {}, title),
        statusHint,
      ),
      el('div', { class: 'sp-mail-compose-head-acts' },
        bccToggleBtn,
        el('button', { type: 'button', class: 'sp-mail-chip', onclick: safeCancel }, '关闭'),
      ),
    ),
    localDraftBar,
    fromSel ? el('label', { class: 'sp-mail-field' }, el('span', {}, lockAccount ? '发件(锁定)' : '发件'), fromSel) : null,
    el('label', { class: 'sp-mail-field sp-mail-ac-wrap' }, el('span', {}, '收件'), toIn, attachContactAutocomplete(toIn)),
    el('label', { class: 'sp-mail-field sp-mail-ac-wrap' }, el('span', {}, '抄送'), ccIn, attachContactAutocomplete(ccIn)),
    bccRow,
    el('label', { class: 'sp-mail-field' }, el('span', {}, '主题'), subIn),
    el('label', { class: 'sp-mail-field' }, el('span', {}, '正文'), bodyIn),
    fileIn,
    attWrap,
    el('div', { class: 'sp-mail-compose-opts' },
      el('label', { class: 'sp-mail-wait-toggle' }, undoChk, el('span', {}, '10 秒发送后悔药（可撤回）')),
      el('label', { class: 'sp-mail-wait-toggle' }, waitChk, el('span', {}, '发出后等回复（3 天提醒）')),
    ),
    el('div', { class: 'sp-mail-compose-acts' },
      sendBtn,
      attachBtn,
      saveNowBtn,
      el('button', { type: 'button', class: 'sp-mail-btn', onclick: safeCancel }, '取消'),
    ),
    errMsg,
  );
  form._isDirty = isDirty;
  form._safeCancel = safeCancel;
  form._dispose = () => {
    disposed = true;
    saveSeq += 1;
    clearTimeout(saveTimer);
    if (saveAbort) saveAbort.abort();
  };

  // 转发原信自动带入原附件（失败项明示提醒，不静默丢弃）
  if (Array.isArray(forwardAttachments) && forwardAttachments.length && forwardFromMsgId && !isFixtureMode()) {
    void (async () => {
      statusHint.textContent = `正在带入原信 ${forwardAttachments.length} 个附件…`;
      const failedNames = [];
      for (const fa of forwardAttachments.slice(0, MAX_ATT_COUNT)) {
        if (disposed || !form.isConnected) return;
        try {
          const copied = await api('/api/mailbox/outbox/attachments/from-message', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              msg_id: forwardFromMsgId,
              part_id: fa.part_id,
              account: forwardFromAccount || account,
            }),
          });
          if (disposed || !form.isConnected) return;
          attList.push(copied);
          renderAtts();
        } catch {
          failedNames.push(fa.name || fa.part_id);
        }
      }
      if (disposed || !form.isConnected) return;
      if (failedNames.length) {
        statusHint.textContent = `部分原附件未能带入：${failedNames.join('、')}`;
        toast(`以下原附件未能自动带入转发：${failedNames.join('、')}`, 'error');
      } else {
        statusHint.textContent = `已自动带入 ${attList.length} 个原附件`;
      }
      scheduleAutoSave();
    })();
  }
  return form;
}

/** 构造全部回复（Reply All）与转发（Forward）的预填参数 */
export function buildReplyAllSeed(m, selfAccount = '') {
  const selfLow = String(selfAccount || '').trim().toLowerCase();
  const extract = (raw) => String(raw || '').split(/[,，;；]/).map((s) => {
    const angle = s.match(/<([^>]+)>/);
    return (angle ? angle[1] : s).trim();
  }).filter((a) => a && a.includes('@') && a.toLowerCase() !== selfLow);
  const primaryTo = extract(m.reply_to || m.from);
  const ccSet = new Set([...extract(m.to), ...extract(m.cc)]);
  for (const t of primaryTo) ccSet.delete(t);
  const subj = m.subject || '';
  const quoted = `${m.date ? new Date(m.date).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }) : ''} ${m.from || ''}:\n${(m.body || '').split('\n').slice(0, 40).map((l) => `> ${l}`).join('\n')}`;
  return {
    title: '全部回复',
    account: m.account || selfAccount,
    lockAccount: true,
    reply_to: m.id,
    to: primaryTo.join(', '),
    cc: [...ccSet].join(', '),
    subject: /^(re|回复|返信)\s*[:：]/i.test(subj) ? subj : `Re: ${subj}`,
    body: `\n\n${quoted}`,
  };
}

export function buildForwardSeed(m, selfAccount = '') {
  const subj = m.subject || '';
  const fwdHeader = [
    '---------- 转发邮件 ----------',
    `发件人：${m.from || ''}`,
    `时间：${m.date ? new Date(m.date).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }) : ''}`,
    `主题：${subj}`,
    m.to ? `收件人：${m.to}` : '',
  ].filter(Boolean).join('\n');
  const fwdAtts = (m.attachments || []).filter((a) => a && a.part_id && !a.cid);
  return {
    title: '转发邮件',
    account: m.account || selfAccount,
    lockAccount: false,
    to: '',
    cc: '',
    subject: /^(fwd?|转发)\s*[:：]/i.test(subj) ? subj : `Fwd: ${subj}`,
    body: `\n\n${fwdHeader}\n\n${m.body || ''}`,
    forwardAttachments: fwdAtts,
    forwardFromMsgId: m.id || '',
    forwardFromAccount: m.account || selfAccount,
  };
}
