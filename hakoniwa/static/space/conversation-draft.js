// 两个入口共用一份未发送内容；只存在当前页面内，不把私人草稿写进持久存储。
import { el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';

// upload：附件传到哪一套。'chat' = 整页对话那套（/api/chat/files，气泡并进整页对话以后用它，计划阶段 2.2）；
// 'butler' = 旧的附件（/api/butler/attachments；旧整页对话 talk-old 11-16 删了，现在没有页面用它，留着给旧桌面）
export function createConversationDraft({ upload = 'butler' } = {}) {
  const listeners = new Set();
  // rootId：当前会话根（null=新开一席）；thread：续聊时传给 /api/butler/run 的上一轮编号
  const state = { text: '', files: [], notes: [], uploading: 0, busy: false, thread: null, rootId: undefined, topic: null };
  let activeBag = { files: state.files, notes: state.notes, uploading: state.uploading };
  const syncBag = () => {
    state.files = activeBag.files;
    state.notes = activeBag.notes;
    state.uploading = activeBag.uploading;
  };
  const emit = () => listeners.forEach(fn => fn(state));
  return {
    state,
    update(patch) {
      if (patch && ('files' in patch || 'notes' in patch || 'uploading' in patch)) {
        if ('files' in patch) activeBag.files = patch.files;
        if ('notes' in patch) activeBag.notes = patch.notes;
        if ('uploading' in patch) activeBag.uploading = patch.uploading;
      }
      Object.assign(state, patch);
      syncBag();
      emit();
    },
    subscribe(fn) { listeners.add(fn); fn(state); return () => listeners.delete(fn); },
    take() {
      const snap = { text: state.text, files: [...state.files], topic: state.topic };
      activeBag = { files: [], notes: [], uploading: 0 };
      Object.assign(state, { text: '', topic: null, focus: null, scope: null });
      syncBag();
      emit();
      return snap;
    },
    restore(snap) {
      // 请求未被接收时保留原稿，也不覆盖等待期间新写的内容。
      state.text = [snap.text, state.text].filter(Boolean).join('\n');
      activeBag.files = [...snap.files, ...activeBag.files];
      state.topic ||= snap.topic;
      syncBag();
      emit();
    },
    swapAttachmentBag(nextBag) {
      const prev = activeBag;
      activeBag = nextBag || { files: [], notes: [], uploading: 0 };
      syncBag();
      return prev;
    },
    remove(id) {
      const file = activeBag.files.find(f => f.id === id);
      if (file?.preview) URL.revokeObjectURL(file.preview);
      activeBag.files = activeBag.files.filter(f => f.id !== id);
      syncBag();
      emit();
    },
    async addFiles(list) {
      const bag = activeBag;
      const files = [...(list || [])];
      if (bag.files.length + bag.uploading + files.length > 4) { toast('每句最多 4 个附件'); return; }
      bag.uploading += files.length;
      if (bag === activeBag) { syncBag(); emit(); }
      for (const file of files) {
        const name = file.name || '粘贴的图片.png';
        const note = { text: `正在识别 ${name}…` };
        bag.notes.push(note);
        if (bag === activeBag) { syncBag(); emit(); }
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
          bag.files.push({
            id,
            name: fileObj?.name || name,
            mime: fileObj?.mime || file.type || '',
            size: fileObj?.size ?? file.size ?? 0,
            kind: isImg ? 'image' : 'file',
            ...(fileObj?.chars != null ? { chars: fileObj.chars } : {}),
            preview: isImg ? URL.createObjectURL(file) : '',
          });
          bag.notes = bag.notes.filter(n => n !== note);
        } catch (e) { note.text = `${name}：${e.message || '没上传成功，请重试'}`; note.bad = true; }
        finally {
          bag.uploading -= 1;
          if (bag === activeBag) { syncBag(); emit(); }
        }
      }
    },
  };
}

/** 判断光标是否处在未闭合的 Markdown 代码围栏（``` 或 ~~~）内部 */
export function isCaretInCodeFence(text, pos) {
  if (!text) return false;
  const end = typeof pos === 'number' && pos >= 0 ? Math.min(pos, text.length) : text.length;
  const before = text.slice(0, end);
  let openFence = '';
  for (const line of before.split('\n')) {
    const m = line.match(/^\s*(`{3,}|~{3,})/);
    if (!m) continue;
    const mark = m[1][0];
    if (!openFence) openFence = mark;
    else if (openFence === mark && /^\s*(`{3,}|~{3,})\s*$/.test(line)) openFence = '';
  }
  return Boolean(openFence);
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
  const sendBtn = el('button', { type: 'button', class: compact ? 'sp-omni-send-btn' : 'sp-talk-send' });
  let lastStopping;
  let lastMeasuredKey = '';
  const grow = () => {
    const val = input.value || '';
    if (!val) {
      if (input.style.height) input.style.height = '';
      lastMeasuredKey = '';
      return;
    }
    if (!input.isConnected || input.offsetParent === null) {
      lastMeasuredKey = '';
      return;
    }
    const key = `${input.clientWidth}:${val}`;
    if (key === lastMeasuredKey) return;
    lastMeasuredKey = key;
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight || 24, 140)}px`;
  };
  const paintSend = (s) => {
    // 有 onStop 时：忙着回答把发送键换成「停下」，保持可点（愿景：停止应可用）
    const stopping = Boolean(s.busy && typeof onStop === 'function');
    sendBtn.disabled = stopping ? false : (s.busy || s.uploading > 0);
    if (stopping === lastStopping) return;
    lastStopping = stopping;
    sendBtn.classList.toggle('is-stop', stopping);
    sendBtn.title = stopping ? '停下这一轮（Esc）' : '发出（回车，Shift+回车换行）';
    sendBtn.setAttribute('aria-label', stopping ? '停下这一轮' : '发送');
    sendBtn.replaceChildren(spIcon(stopping ? 'stop' : 'send'));
    sendBtn.onclick = stopping ? onStop : onSend;
  };
  const fileNodes = new Map();
  const noteNodes = new Map();

  function paintTray({ files, notes }) {
    // Draft text and upload-progress updates share the same event; preserve
    // existing chips so typing doesn't reset focus or reannounce attachments.
    const activeChip = document.activeElement?.closest('.sp-talk-file');
    const oldOrder = [...tray.children];
    const wanted = files.map(f => {
      if (!fileNodes.has(f)) {
        fileNodes.set(f, el('span', { class: 'sp-talk-file' },
          f.preview ? el('img', { src: f.preview, alt: '', class: 'sp-draft-thumb' }) : spIcon('fileText'),
          el('span', { class: 'sp-talk-file-name' }, f.name),
          el('button', { type: 'button', class: 'sp-talk-file-x', 'aria-label': `不发 ${f.name}`, onclick: () => draft.remove(f.id) }, spIcon('close'))));
      }
      return fileNodes.get(f);
    });
    for (const n of notes) {
      if (!noteNodes.has(n)) noteNodes.set(n, el('span', { class: 'sp-talk-file is-note' }));
      const node = noteNodes.get(n);
      node.classList.toggle('is-bad', Boolean(n.bad));
      if (node.textContent !== n.text) node.textContent = n.text;
      wanted.push(node);
    }
    for (const [source, node] of fileNodes) if (!files.includes(source)) { node.remove(); fileNodes.delete(source); }
    for (const [source, node] of noteNodes) if (!notes.includes(source)) { node.remove(); noteNodes.delete(source); }
    let cursor = tray.firstElementChild;
    for (const node of wanted) {
      if (node === cursor) cursor = cursor.nextElementSibling;
      else tray.insertBefore(node, cursor);
    }
    const removedAt = oldOrder.indexOf(activeChip);
    if (removedAt >= 0 && !wanted.includes(activeChip)) {
      const nextButton = wanted.slice(removedAt).concat(wanted.slice(0, removedAt).reverse())
        .map(node => node.querySelector('button')).find(Boolean);
      (nextButton || input).focus({ preventScroll: true });
    }
  }

  const unsubscribe = draft.subscribe(s => {
    if (input.value !== s.text) input.value = s.text;
    grow(); paintSend(s); paintTray(s);
  });
  input.addEventListener('input', () => draft.update({ text: input.value }));
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      if (isCaretInCodeFence(input.value, input.selectionStart)) return;   // 代码块内回车直接换行，不发出半截代码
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
