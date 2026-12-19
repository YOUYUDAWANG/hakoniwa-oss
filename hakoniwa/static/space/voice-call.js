import { readSseResponse } from './chat-sse.js';

const $ = (id) => document.getElementById(id);
const synth = window.speechSynthesis;
const RATE_KEY = 'hk.voice.rate';
const VALID_RATES = new Set(['0.85', '1', '1.15', '1.3', '1.5']);
const MAX_RECORD_MS = 60_000;
const MAX_RECORD_BYTES = 7 * 1024 * 1024;

function monoNow() {
  if (typeof performance !== 'undefined' && typeof performance.now === 'function') return performance.now();
  return Date.now();
}

const state = {
  thread: null, recorder: null, stream: null, acquiring: false, recording: false, transcribing: false, sending: false,
  assistant: null, stopRequested: false, speechEpoch: 0, turnEpoch: 0, turnSettled: true, closed: false,
  captureEpoch: 0, refreshEpoch: 0, submitIntent: 'none', transcribeController: null,
  recStartedMono: 0, recBytes: 0, trackEndedSeen: false, recTickTimer: null,
  readOnlyBlocked: false,
  voices: [], messages: new Map(), limitTimer: null, controller: null, utterance: null, playbackMessage: null, playback: new Map(),
};
// These are browser events, never acoustic or user-experience measurements.
window.__headphoneTelemetry = { microphoneRequests: 0, speechStarts: [], localStops: [], playbackEvents: [], submitted: 0 };
const status = (text) => { $('status').textContent = text; };
const plain = (m) => (m?.parts || []).filter(p => p.type === 'text').map(p => p.text || '').join('\n');

/** 纯文本朗读清洗（严禁引入 innerHTML/DOM 解析）：去掉 Markdown 标记、代码块与裸链接，不改动页面展示文本。 */
function speechPlainText(raw) {
  let s = String(raw || '');
  if (!s.trim()) return '';
  s = s.replace(/```[\s\S]*?```/g, '，代码段略过，');
  s = s.replace(/!\[[^\]]*\]\([^)]*\)/g, '');
  s = s.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  s = s.replace(/https?:\/\/[^\s<>()]+/gi, '');
  s = s.replace(/`([^`\n]+)`/g, '$1');
  s = s.replace(/^\s{0,3}#{1,6}\s+/gm, '');
  s = s.replace(/^\s*>\s?/gm, '');
  s = s.replace(/^\s*[-*+]\s+/gm, '');
  s = s.replace(/(\*\*|__|~~|\*|_)/g, '');
  s = s.replace(/\s+/g, ' ').trim();
  return s;
}

function readStoredRate() {
  try {
    const v = typeof localStorage !== 'undefined' ? localStorage.getItem(RATE_KEY) : null;
    return v && VALID_RATES.has(v) ? v : '1';
  } catch {
    return '1';
  }
}

function saveStoredRate(val) {
  try {
    if (typeof localStorage !== 'undefined' && VALID_RATES.has(val)) localStorage.setItem(RATE_KEY, val);
  } catch { /* ignore */ }
}

function currentSpeechRate() {
  const sel = $('rate');
  const raw = sel && VALID_RATES.has(String(sel.value)) ? String(sel.value) : readStoredRate();
  const num = Number(raw);
  return Number.isFinite(num) && num >= 0.5 && num <= 2.0 ? num : 1.0;
}

function formatTimerText(ms) {
  const sec = Math.max(0, Math.min(60, Math.floor(ms / 1000)));
  const mm = String(Math.floor(sec / 60)).padStart(2, '0');
  const ss = String(sec % 60).padStart(2, '0');
  return `${mm}:${ss} / 01:00`;
}

function updateRecTimer() {
  const timerEl = $('recTimer');
  if (!timerEl) return;
  if (!state.recording) {
    timerEl.hidden = true;
    timerEl.textContent = '00:00 / 01:00';
    return;
  }
  timerEl.hidden = false;
  timerEl.textContent = formatTimerText(monoNow() - state.recStartedMono);
}

function clearRecTicker() {
  if (state.recTickTimer != null) {
    clearTimeout(state.recTickTimer);
    state.recTickTimer = null;
  }
}

function startRecTicker(epoch) {
  clearRecTicker();
  updateRecTimer();
  const tick = () => {
    if (state.closed || !state.recording || epoch !== state.captureEpoch) {
      clearRecTicker();
      updateRecTimer();
      return;
    }
    if (monoNow() - state.recStartedMono >= MAX_RECORD_MS && state.submitIntent === 'none') {
      abortCapture('timeout', '已达 60 秒上限，录音已停止（未发送）');
      return;
    }
    updateRecTimer();
    state.recTickTimer = setTimeout(tick, 250);
  };
  state.recTickTimer = setTimeout(tick, 250);
}

async function json(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', ...options });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const err = new Error(data?.detail || data?.error || `HTTP ${response.status}`);
    err.status = response.status;
    err.code = data?.error || '';
    throw err;
  }
  // 2xx 响应严格校验 JSON，绝不把无效响应体伪装成空成功对象
  const data = await response.json();
  if (!data || typeof data !== 'object') throw new Error('服务返回了无效响应');
  return data;
}

function handleReadOnlyError(error) {
  if (error?.status === 403 && error?.code === 'read_only') {
    state.readOnlyBlocked = true;
    setControls();
    status('当前是只读旁观模式，不能发送语音或消息');
    return true;
  }
  return false;
}

function setControls() {
  const locked = !state.thread || state.closed || state.readOnlyBlocked;
  $('record').disabled = locked || state.acquiring || ((state.sending || state.transcribing) && !state.recording);
  $('record').textContent = state.recording ? '说完了，发送' : '开始说话';
  const cancelBtn = $('cancelRec');
  if (cancelBtn) {
    cancelBtn.hidden = !state.recording;
    cancelBtn.disabled = !state.recording;
  }
  $('send').disabled = locked || state.acquiring || state.sending || state.transcribing || state.recording;
  document.body.dataset.recording = String(state.recording);
  updateRecTimer();
}

function renderMessage(message) {
  if (!message?.id) return;
  state.messages.set(message.id, message);
  let row = document.getElementById(`message-${message.id}`);
  if (!row) {
    row = document.createElement('article'); row.id = `message-${message.id}`;
    $('messages').append(row);
  }
  row.className = `utterance ${message.role}`;
  row.replaceChildren();
  const by = document.createElement('span'); by.className = 'by';
  by.textContent = message.role === 'user' ? '你' : '小夏';
  const text = document.createElement('div'); text.textContent = plain(message) || message.error || (message.status === 'streaming' ? '正在想…' : '');
  row.append(by, text);
  if ((message.parts || []).some(p => p.type !== 'text')) {
    const details = document.createElement('a'); details.href = `/#/space/talk?thread=${state.thread.id}`;
    details.textContent = '查看工具结果或待确认事项'; row.append(details);
  }
  if (message.role === 'assistant' && plain(message)) {
    const replay = document.createElement('button'); replay.type = 'button'; replay.textContent = '朗读';
    replay.addEventListener('click', () => state.utterance && state.playbackMessage === message.id ? stopAudio() : speak(plain(message), message.id));
    const receipt = document.createElement('span'); receipt.className = 'playback-status'; receipt.setAttribute('aria-live', 'polite');
    row.append(replay, receipt); updatePlaybackRow(message.id);
  }
  row.scrollIntoView({ block: 'nearest' });
}

function loadVoices() {
  state.voices = (synth?.getVoices() || []).filter(v => v.localService && /^(zh|ja)(-|_)/i.test(v.lang));
  const previous = $('voice').value;
  $('voice').replaceChildren(new Option('自动中日语', ''));
  for (const voice of state.voices) $('voice').add(new Option(`${voice.name} · ${voice.lang}`, voice.voiceURI));
  if (state.voices.some(v => v.voiceURI === previous)) $('voice').value = previous;
}

const playbackLabels = { pending: '准备朗读', playing: '正在朗读', completed: '朗读完成', cancelled: '已停止朗读', failed: '朗读失败' };
function updatePlaybackRow(messageId) {
  const row = document.getElementById(`message-${messageId}`);
  const phase = state.playback.get(messageId);
  const receipt = row?.querySelector('.playback-status');
  if (receipt) receipt.textContent = playbackLabels[phase] || '';
  const replay = row?.querySelector('button');
  if (replay) replay.textContent = ['pending', 'playing'].includes(phase) ? '停止朗读' : '朗读';
}
function playbackEvent(phase, messageId) {
  if (messageId != null) { state.playback.set(messageId, phase); updatePlaybackRow(messageId); }
  window.__headphoneTelemetry.playbackEvents.push({ at: performance.now(), messageId, phase, evidence: 'browser_speech_event' });
}
function stopAudio() {
  const t = performance.now();
  state.speechEpoch++;
  // Detach before cancel: native cancellation may synchronously deliver callbacks.
  if (state.utterance) playbackEvent('cancelled', state.playbackMessage);
  state.utterance = null; state.playbackMessage = null; synth?.cancel();
  window.__headphoneTelemetry.localStops.push({ at: t, browserCancelReturnedMs: performance.now() - t });
}

function speak(text, messageId = null) {
  stopAudio();
  if (state.closed || !$('readAloud').checked) return;
  const cleaned = speechPlainText(text);
  if (!cleaned) return;
  const selected = $('voice').value;
  const language = /[\u3040-\u30ff]/.test(cleaned) ? 'ja' : 'zh';
  const voice = state.voices.find(v => v.voiceURI === selected) || state.voices.find(v => v.name === (language === 'ja' ? 'Kyoko' : 'Tingting')) || state.voices.find(v => v.lang.startsWith(language));
  if (!voice || !synth) { playbackEvent('failed', messageId); status('本机没有可用的中日语声音，回复仍可阅读'); return; }
  const epoch = state.speechEpoch;
  const utterance = new SpeechSynthesisUtterance(cleaned);
  utterance.voice = voice; utterance.lang = voice.lang; utterance.rate = currentSpeechRate();
  state.utterance = utterance; state.playbackMessage = messageId;
  let started = false;
  const current = () => epoch === state.speechEpoch && state.utterance === utterance;
  const settle = (phase, msg) => {
    if (!current()) return;
    state.utterance = null; state.playbackMessage = null;
    playbackEvent(phase, messageId); status(msg);
  };
  playbackEvent('pending', messageId);
  utterance.onstart = () => { if (current() && !started) {
    started = true;
    window.__headphoneTelemetry.speechStarts.push({ at: performance.now(), messageId, evidence: 'browser_speech_event' });
    playbackEvent('playing', messageId); status('小夏在说话');
  } };
  utterance.onend = () => settle(started ? 'completed' : 'failed', started ? '继续说吧' : '未能确认朗读，文字已保留');
  utterance.onerror = (event) => settle(['canceled', 'interrupted'].includes(event.error) ? 'cancelled' : 'failed', '朗读已停止，文字已保留');
  try { synth.speak(utterance); }
  catch { settle('failed', '朗读没成功，文字已保留'); }
}

async function refresh() {
  if (!state.thread || state.sending || state.transcribing || state.recording || state.acquiring) return null;
  const reqEpoch = ++state.refreshEpoch;
  const activeThreadId = state.thread.id;
  let result = await json(`/api/chat/threads/${activeThreadId}?limit=80`);
  if (state.closed || reqEpoch !== state.refreshEpoch || state.thread?.id !== activeThreadId) return null;
  const latest = result.messages.at(-1);
  // Match bubble_thread: latest streaming, otherwise latest assistant continuation.
  const byId = new Map(result.messages.map(m => [m.id, m]));
  let leaf = latest?.status === 'streaming' ? latest : result.messages.findLast(m => m.role === 'assistant');
  let pages = 1;
  const older = async () => {
    if (!result.has_more || !result.earliest_id || pages >= 5) return false;
    result = await json(`/api/chat/threads/${activeThreadId}?limit=80&before_id=${result.earliest_id}`);
    if (state.closed || reqEpoch !== state.refreshEpoch) return false;
    pages++;
    for (const m of result.messages) byId.set(m.id, m);
    return true;
  };
  while (!leaf && await older()) leaf = result.messages.findLast(m => m.role === 'assistant');
  if (state.closed || reqEpoch !== state.refreshEpoch || state.sending || state.recording || state.transcribing) return null;
  const path = [];
  for (let cursor = leaf; cursor;) {
    path.unshift(cursor);
    if (path.length >= 80 || cursor.parent_id == null) break;
    while (!byId.has(cursor.parent_id) && await older()) { /* recover ancestor across sibling pages */ }
    cursor = byId.get(cursor.parent_id);
  }
  if (state.closed || reqEpoch !== state.refreshEpoch || state.sending) return null;
  state.messages.clear(); $('messages').replaceChildren();
  if (path[0]?.parent_id != null) {
    const earlier = document.createElement('a'); earlier.href = $('back').href;
    earlier.textContent = '更早的分支记录请回原对话查看'; $('messages').append(earlier);
  }
  for (const message of path) renderMessage(message);
  return latest?.role === 'assistant' && latest.status === 'streaming' ? latest : null;
}

function reportStopResult(res, turnEpoch = state.turnEpoch, assistantId = state.assistant) {
  void assistantId;
  if (state.closed || turnEpoch !== state.turnEpoch || state.turnSettled) return;
  if (!res?.sent) {
    status(state.sending ? '朗读与采音已停；回复尚在排队，拿到编号后将自动发停止请求' : '朗读与采音已停');
    return;
  }
  if (res.status === 'stopping') {
    status('朗读已停，正在等待后台安全停下…');
  } else if (res.status === 'done') {
    status('朗读已停；这一轮已完成，完整回复已保留');
  } else if (res.status === 'failed') {
    status('朗读已停；这一轮已结束，原始状态已保留');
  } else if (res.status === 'stopped' || res.stopped === true) {
    status('朗读已停，停止请求已确认');
  } else {
    status('朗读已停，后台停止状态未确认，请刷新核对');
  }
}

async function stopGeneration(expectedTurnEpoch = state.turnEpoch) {
  stopAudio();
  if (!state.sending || state.turnSettled || expectedTurnEpoch !== state.turnEpoch) {
    return { sent: false };
  }
  state.stopRequested = true;
  const targetId = state.assistant;
  if (targetId && state.sending && !state.turnSettled) {
    try {
      const res = await json(`/api/chat/messages/${targetId}/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      return { sent: true, assistantId: targetId, ...res };
    } catch (err) {
      if (expectedTurnEpoch === state.turnEpoch) state.stopRequested = false;
      throw err;
    }
  }
  return { sent: false };
}

async function follow(response, epoch, turnEpoch = state.turnEpoch) {
  let final = null;
  await readSseResponse(response, (event, data) => {
    if (event === 'start') {
      state.assistant = data.assistant?.id;
      renderMessage(data.user); renderMessage(data.assistant);
      if (state.stopRequested && turnEpoch === state.turnEpoch && !state.turnSettled) {
        const targetId = state.assistant;
        void stopGeneration(turnEpoch)
          .then((res) => reportStopResult(res, turnEpoch, targetId))
          .catch((e) => {
            if (!state.closed && turnEpoch === state.turnEpoch && !state.turnSettled) {
              status(`朗读已停，停止请求没送达：${e.message}`);
            }
          });
      }
    } else if (event === 'nijika') {
      $('live').textContent = data.text || data.said || data.status || '正在想…';
    } else if (event === 'done' || event === 'error') {
      state.turnSettled = true;
      state.assistant = null;
      final = data.message; renderMessage(final);
    }
  });
  $('live').textContent = '';
  if (!final) throw new Error('连接中断。刷新记录查看结果，请勿重复发送');
  if (state.closed) return;
  if (final.status === 'failed') status(final.error || '这一轮没有完成');
  else if (final.status === 'stopped') status('已停下，文字和已完成的操作保留');
  else if (state.stopRequested) status('这一轮已完成（停止指令晚于完成），完整回复已保留');
  else { status('回复已收到'); if (state.speechEpoch === epoch) speak(plain(final), final.id); }
}

async function send(text, { clearInput = false } = {}) {
  if (!text.trim() || state.sending || state.transcribing || state.closed || state.readOnlyBlocked || !state.thread) return;
  stopAudio();
  ++state.refreshEpoch;
  const turnEpoch = ++state.turnEpoch;
  state.sending = true; state.turnSettled = false; state.stopRequested = false; state.assistant = null;
  state.controller = typeof AbortController === 'function' ? new AbortController() : null;
  const epoch = state.speechEpoch;
  setControls(); status('已送出，等小夏回答…');
  try {
    const response = await fetch('/api/chat/bubble', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, signal: state.controller?.signal,
      body: JSON.stringify({ text, thread_id: state.thread.id, reply_form: 'bubble' }) });
    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      const err = new Error(errData?.detail || errData?.error || `HTTP ${response.status}`);
      err.status = response.status; err.code = errData?.error || '';
      throw err;
    }
    // Clear only after a confirmed start and only when submitted from the text input (preserve user draft during voice send).
    await follow(response, epoch, turnEpoch);
    if (clearInput && $('text').value === text) $('text').value = '';
    window.__headphoneTelemetry.submitted++;
  } catch (error) {
    if (!state.closed && !handleReadOnlyError(error)) status(error.message);
  }
  finally { state.sending = false; state.turnSettled = true; state.assistant = null; state.controller = null; setControls(); }
}

function hasEndedTrack(stream) {
  try {
    return (stream?.getTracks?.() || []).some(t => t.readyState === 'ended');
  } catch {
    return false;
  }
}

function stopStreamTracks(stream) {
  for (const track of stream?.getTracks?.() || []) {
    try { track.onended = null; track.stop(); } catch { /* ignore */ }
  }
}

function releaseMic() {
  stopStreamTracks(state.stream);
  state.stream = null;
  state.recorder = null;
  clearTimeout(state.limitTimer);
  state.limitTimer = null;
  clearRecTicker();
}

function abortCapture(reason, message = '') {
  state.submitIntent = reason;
  ++state.captureEpoch;
  state.transcribeController?.abort();
  state.transcribeController = null;
  const rec = state.recorder;
  if (rec?.state === 'recording') {
    try { rec.stop(); } catch { /* ignore */ }
  }
  releaseMic();
  state.acquiring = false;
  state.recording = false;
  state.transcribing = false;
  setControls();
  if (message && !state.closed) status(message);
}

async function record() {
  if (state.recording) {
    // P0-4 门禁：手动完成前先校验音轨状态、单调时钟 60s 上限、已录体积与录音器状态，任意超限立即中止且绝不提交
    if (state.trackEndedSeen || hasEndedTrack(state.stream)) {
      abortCapture('track_ended', '麦克风已断开，录音已停止（未发送）');
      return;
    }
    if (monoNow() - state.recStartedMono >= MAX_RECORD_MS) {
      abortCapture('timeout', '已达 60 秒上限，录音已停止（未发送）');
      return;
    }
    if (state.recBytes >= MAX_RECORD_BYTES) {
      abortCapture('size_limit', '录音已达 7MB 上限，已停止（未发送）');
      return;
    }
    if (!state.recorder || state.recorder.state !== 'recording') {
      abortCapture('cancel', '录音已中断，请重新说');
      return;
    }
    state.submitIntent = 'manual';
    state.recording = false;
    state.transcribing = true;
    clearTimeout(state.limitTimer);
    clearRecTicker();
    const rec = state.recorder;
    setControls();
    try {
      rec.stop();
    } catch {
      abortCapture('cancel', '录音结束异常，请重新说');
    }
    return;
  }
  if (state.closed || state.readOnlyBlocked || state.sending || state.transcribing || state.acquiring || document.hidden) return;
  stopAudio();
  const captureEpoch = ++state.captureEpoch;
  state.submitIntent = 'none';
  state.recBytes = 0;
  state.trackEndedSeen = false;
  state.acquiring = true;
  setControls();
  status('正在打开麦克风…');
  try {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw new Error('这个浏览器暂不支持录音，请使用本机 Chrome 或 Safari');
    window.__headphoneTelemetry.microphoneRequests++;
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
    // B1 门禁：等待麦克风授权期间若切到后台、页面关闭或被取消，立刻停轨且绝不进入录音态
    if (state.closed || document.hidden || captureEpoch !== state.captureEpoch) {
      stopStreamTracks(stream);
      if (captureEpoch === state.captureEpoch) { state.acquiring = false; setControls(); }
      return;
    }
    state.acquiring = false;
    state.stream = stream;
    const mimeType = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'].find(type => MediaRecorder.isTypeSupported(type));
    const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});
    state.recorder = recorder; const chunks = []; let bytes = 0; let sessionTrackEnded = false;

    for (const track of stream.getTracks?.() || []) {
      track.onended = () => {
        sessionTrackEnded = true;
        if (state.closed || captureEpoch !== state.captureEpoch) return;
        state.trackEndedSeen = true;
        if (state.recording && state.submitIntent === 'none') {
          abortCapture('track_ended', '麦克风已断开，录音已停止（未发送）');
        }
      };
    }

    recorder.ondataavailable = event => {
      if (captureEpoch !== state.captureEpoch) return;
      if (event.data.size) { chunks.push(event.data); bytes += event.data.size; state.recBytes = bytes; }
      if (bytes >= MAX_RECORD_BYTES && recorder.state === 'recording' && state.submitIntent === 'none') {
        abortCapture('size_limit', '录音已达 7MB 上限，已停止（未发送）');
      }
    };
    recorder.onerror = () => {
      stopStreamTracks(stream);
      if (captureEpoch !== state.captureEpoch) return;
      abortCapture('cancel', '录音失败，请重新说');
    };
    recorder.onstop = async () => {
      const trackDeadBeforeStop = sessionTrackEnded || state.trackEndedSeen || hasEndedTrack(stream);
      stopStreamTracks(stream);
      // 过期会话的 onstop 绝不修改当前会话的 transcribing / stream / 按钮状态
      if (state.closed || captureEpoch !== state.captureEpoch) {
        chunks.length = 0;
        return;
      }
      const intent = state.submitIntent;
      const elapsed = monoNow() - state.recStartedMono;
      releaseMic();
      state.recording = false;
      if (intent !== 'manual' || document.hidden) {
        chunks.length = 0;
        state.transcribing = false;
        setControls();
        return;
      }
      if (trackDeadBeforeStop) {
        chunks.length = 0;
        state.transcribing = false;
        setControls();
        status('麦克风已断开，录音已停止（未发送）');
        return;
      }
      if (elapsed >= MAX_RECORD_MS) {
        chunks.length = 0;
        state.transcribing = false;
        setControls();
        status('已达 60 秒上限，录音已停止（未发送）');
        return;
      }
      const type = recorder.mimeType || 'audio/webm';
      const blob = new Blob(chunks, { type });
      chunks.length = 0;
      const finalBytes = Math.max(bytes, typeof blob.size === 'number' ? blob.size : 0);
      if (finalBytes >= MAX_RECORD_BYTES) {
        state.transcribing = false;
        setControls();
        status('录音已达 7MB 上限，已停止（未发送）');
        return;
      }
      if (finalBytes <= 0) {
        state.transcribing = false;
        setControls();
        status('没有录到声音，再说一次吧');
        return;
      }
      state.transcribing = true;
      setControls();
      status('正在转成文字…');
      const ac = typeof AbortController === 'function' ? new AbortController() : null;
      state.transcribeController = ac;
      try {
        const result = await json(`/api/chat/transcribe?name=earphone.${type.includes('mp4') ? 'm4a' : 'webm'}`,
          { method: 'POST', headers: { 'Content-Type': type }, body: blob, signal: ac?.signal });
        if (state.closed || document.hidden || captureEpoch !== state.captureEpoch) return;
        if (!result.text?.trim()) { status('没有听清，再说一次吧'); return; }
        state.transcribing = false;
        await send(result.text, { clearInput: false });
      } catch (error) {
        if (error?.name === 'AbortError') return;
        if (!state.closed && captureEpoch === state.captureEpoch && !handleReadOnlyError(error)) {
          status(`转写失败：${error.message}`);
        }
      } finally {
        if (state.transcribeController === ac) state.transcribeController = null;
        if (captureEpoch === state.captureEpoch) { state.transcribing = false; setControls(); }
      }
    };
    state.recStartedMono = monoNow();
    recorder.start(1000);
    state.recording = true;
    startRecTicker(captureEpoch);
    status('正在听 · 说完后按发送');
    // B1 门禁：60 秒上限仅停止采音，绝不自动转写或自动发送
    state.limitTimer = setTimeout(() => {
      if (captureEpoch === state.captureEpoch && state.recording && state.submitIntent === 'none') {
        abortCapture('timeout', '已达 60 秒上限，录音已停止（未发送）');
      }
    }, MAX_RECORD_MS);
  } catch (error) {
    if (captureEpoch === state.captureEpoch) {
      state.acquiring = false;
      state.recording = false;
      releaseMic();
      status(error.name === 'NotAllowedError' ? '未获得麦克风权限，仍可以打字' : error.message);
    }
  } finally {
    if (captureEpoch === state.captureEpoch) {
      state.acquiring = false;
      setControls();
    }
  }
}

function end() {
  state.closed = true;
  ++state.refreshEpoch;
  abortCapture('cancel');
  stopAudio();
  // Closing audio does not cancel an already authorized task; it continues in the same chat.
  state.controller?.abort();
  setControls();
  status('已结束。正在处理的事可回到原对话查看');
}

const rateEl = $('rate');
if (rateEl) {
  rateEl.value = readStoredRate();
  rateEl.addEventListener('change', () => { saveStoredRate(String(rateEl.value)); });
}

$('record').addEventListener('click', () => void record());
$('cancelRec')?.addEventListener('click', () => {
  if (!state.recording) return;
  abortCapture('cancel', '已取消录音，没有发送');
});
$('stop').addEventListener('click', () => {
  abortCapture('cancel');
  if (!state.sending || state.turnSettled) {
    stopAudio();
    status('朗读与采音已停');
    return;
  }
  const turnEpoch = state.turnEpoch;
  const targetId = state.assistant;
  void stopGeneration(turnEpoch)
    .then((res) => reportStopResult(res, turnEpoch, targetId))
    .catch((e) => {
      if (!state.closed && turnEpoch === state.turnEpoch && !state.turnSettled) {
        status(`朗读已停，后台停止未确认：${e.message}`);
      }
    });
});
$('end').addEventListener('click', end);
$('readAloud').addEventListener('change', () => { if (!$('readAloud').checked) stopAudio(); });
$('textForm').addEventListener('submit', e => { e.preventDefault(); void send($('text').value, { clearInput: true }); });
$('refresh').addEventListener('click', () => void refresh().then(() => status('记录已刷新')).catch(e => status(e.message)));
window.addEventListener('pagehide', end);
document.addEventListener('visibilitychange', () => {
  if (document.hidden && (state.acquiring || state.recording || state.transcribing)) {
    abortCapture('background', '已暂停录音，没有发送');
  }
});
synth?.addEventListener('voiceschanged', loadVoices); loadVoices();

async function openThread() {
  const threadId = new URLSearchParams(location.search).get('thread');
  if (!threadId || !/^[1-9]\d*$/.test(threadId)) throw new Error('请从小夏的原对话进入耳机模式');
  // 只核对指定对话的角色、归属与写权限。取首个可能的消息 ID 之前的空窗口，避免把预检当作已读。
  const preflight = await json(`/api/chat/threads/${threadId}?before_id=1`);
  if (state.closed) return;
  if (preflight.read_only === true) {
    state.readOnlyBlocked = true;
    setControls();
    throw new Error('当前是只读旁观模式，不能使用耳机语音对话');
  }
  const selectedThread = preflight.thread;
  if (!selectedThread || Number(selectedThread.id) !== Number(threadId)) throw new Error('暂时接不到对话，请从原对话重新进入');
  if (selectedThread.persona_id && selectedThread.persona_id !== 'nijika') throw new Error('耳机内测暂时只支持小夏，请返回她的对话');
  if (selectedThread.by) throw new Error('耳机模式只支持本人与小夏的私密对话，不支持 Agent 对话');
  if (selectedThread.archived === true) throw new Error('这段对话已归档，请先找回后再进入耳机模式');
  state.thread = selectedThread;
  $('threadTitle').textContent = state.thread.title || '这段对话';
  $('back').href = `/#/space/talk?thread=${state.thread.id}`;
  const pending = await refresh();
  if (state.closed) return;
  setControls(); status('准备好了。按一下开始说话');
  if (pending) {
    const turnEpoch = ++state.turnEpoch;
    state.sending = true; state.turnSettled = false; state.stopRequested = false; state.assistant = pending.id; setControls();
    try { await follow(await fetch(`/api/chat/messages/${pending.id}/events`, { credentials: 'same-origin' }), -1, turnEpoch); }
    finally { state.sending = false; state.turnSettled = true; state.assistant = null; setControls(); }
  }
}

await openThread().catch(error => { if (!state.closed) status(error.message); });
