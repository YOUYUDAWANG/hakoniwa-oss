// 两个入口共用一份未发送内容；只存在当前页面内，不把私人草稿写进持久存储。
import { el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';

// upload：附件传到哪一套。'chat' = 整页对话那套（/api/chat/files，气泡并进整页对话以后用它，计划阶段 2.2）；
// 'butler' = 旧的附件（/api/butler/attachments；旧整页对话 talk-old 11-16 删了，现在没有页面用它，留着给旧桌面）
export function createConversationDraft({ upload = 'butler' } = {}) {
  const listeners = new Set();
  // rootId：当前会话根（null=新开一席）；thread：续聊时传给 /api/butler/run 的上一轮编号
  const state = { text: '', files: [], notes: [], uploading: 0, busy: false, thread: null, rootId: undefined, topic: null };
  const emit = () => listeners.forEach(fn => fn(state));
  return {
    state,
    update(patch) { Object.assign(state, patch); emit(); },
    subscribe(fn) { listeners.add(fn); fn(state); return () => listeners.delete(fn); },
    take() { const snap = { text: state.text, files: [...state.files], topic: state.topic }; Object.assign(state, { text: '', files: [], topic: null, notes: [] }); emit(); return snap; },
    restore(snap) {
      // 请求未被接收时保留原稿，也不覆盖等待期间新写的内容。
      state.text = [snap.text, state.text].filter(Boolean).join('\n');
      state.files = [...snap.files, ...state.files];
      state.topic ||= snap.topic;
      emit();
    },
    remove(id) {
      const file = state.files.find(f => f.id === id);
      if (file?.preview) URL.revokeObjectURL(file.preview);
      state.files = state.files.filter(f => f.id !== id); emit();
    },
    async addFiles(list) {
      const files = [...(list || [])];
      if (state.files.length + state.uploading + files.length > 4) { toast('每句最多 4 个附件'); return; }
      state.uploading += files.length; emit();
      for (const file of files) {
        const name = file.name || '粘贴的图片.png';
        const note = { text: `正在识别 ${name}…` };
        state.notes.push(note); emit();
        try {
          const cap = upload === 'chat' ? 20 : 10;
          if (file.size > cap * 1024 * 1024) throw Error(`超过 ${cap} MB`);
          const got = await api(`${upload === 'chat' ? '/api/chat/files' : '/api/butler/attachments'}?name=${encodeURIComponent(name)}`, {
            method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
          });
          const fileObj = upload === 'chat' ? got?.file : null;
          const id = fileObj ? fileObj.id : got.id;
          if (!id) throw Error('没拿到文件编号');
          const isImg = /^image\//.test(file.type || '') || fileObj?.kind === 'image';
          state.files.push({
            id,
            name: fileObj?.name || name,
            mime: fileObj?.mime || file.type || '',
            size: fileObj?.size ?? file.size ?? 0,
            kind: isImg ? 'image' : 'file',
            ...(fileObj?.chars != null ? { chars: fileObj.chars } : {}),
            preview: isImg ? URL.createObjectURL(file) : '',
          });
          state.notes = state.notes.filter(n => n !== note);
        } catch (e) { note.text = `${name}：${e.message || '没上传成功，请重试'}`; note.bad = true; }
        finally { state.uploading -= 1; emit(); }
      }
    },
  };
}

export function createDraftComposer(draft, { compact = false, onSend, onStop = null } = {}) {
  const input = el('textarea', {
    class: compact ? 'sp-omni-input' : 'sp-talk-input', rows: '1',
    placeholder: '说点什么…',
    'aria-label': compact ? '对话输入栏' : '输入消息',
  });
  const tray = el('div', { class: 'sp-talk-tray', 'aria-live': 'polite' });
  const fileInput = el('input', { type: 'file', hidden: true, multiple: true,
    accept: '.png,.jpg,.jpeg,.webp,.pdf,.docx,.txt,.md,.csv', 'aria-label': '选图片或文件' });
  const attachBtn = el('button', { type: 'button', class: 'sp-talk-attach', title: '发图片或文件', 'aria-label': '发图片或文件', onclick: () => fileInput.click() }, spIcon('clip'));
  const sendBtn = el('button', { type: 'button', class: compact ? 'sp-omni-send-btn' : 'sp-talk-send',
    title: '发出（回车，Shift+回车换行）', 'aria-label': '发送', onclick: onSend }, spIcon('send'));
  const grow = () => { input.style.height = 'auto'; input.style.height = `${Math.min(input.scrollHeight || 24, 140)}px`; };
  const paintSend = (s) => {
    // 有 onStop 时：忙着回答把发送键换成「停下」，保持可点（愿景：停止应可用）
    const stopping = Boolean(s.busy && typeof onStop === 'function');
    sendBtn.disabled = stopping ? false : (s.busy || s.uploading > 0);
    sendBtn.classList.toggle('is-stop', stopping);
    sendBtn.title = stopping ? '停下这一轮（Esc）' : '发出（回车，Shift+回车换行）';
    sendBtn.setAttribute('aria-label', stopping ? '停下这一轮' : '发送');
    sendBtn.replaceChildren(spIcon(stopping ? 'stop' : 'send'));
    sendBtn.onclick = stopping ? onStop : onSend;
  };
  const unsubscribe = draft.subscribe(s => {
    if (input.value !== s.text) input.value = s.text;
    grow(); paintSend(s);
    tray.replaceChildren(...s.files.map(f => el('span', { class: 'sp-talk-file' },
      f.preview ? el('img', { src: f.preview, alt: '', class: 'sp-draft-thumb' }) : spIcon('fileText'),
      el('span', { class: 'sp-talk-file-name' }, f.name),
      el('button', { type: 'button', class: 'sp-talk-file-x', 'aria-label': `不发 ${f.name}`, onclick: () => draft.remove(f.id) }, spIcon('close')))),
    ...s.notes.map(n => el('span', { class: `sp-talk-file is-note${n.bad ? ' is-bad' : ''}` }, n.text)));
  });
  input.addEventListener('input', () => draft.update({ text: input.value }));
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      if (draft.state.busy) return;   // 回答中回车不重发、也不当停止（停止用按钮 / Esc）
      onSend();
    }
  });
  input.addEventListener('paste', e => { if (e.clipboardData?.files?.length) { e.preventDefault(); draft.addFiles(e.clipboardData.files); } });
  fileInput.addEventListener('change', () => { const files = [...fileInput.files]; fileInput.value = ''; draft.addFiles(files); });
  const bindDrop = root => {
    root.addEventListener('dragover', e => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); });
    root.addEventListener('drop', e => { if (e.dataTransfer?.files?.length) { e.preventDefault(); draft.addFiles(e.dataTransfer.files); } });
  };
  return { input, tray, fileInput, attachBtn, sendBtn, grow, bindDrop, unsubscribe };
}
