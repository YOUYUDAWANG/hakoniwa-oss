// 网页阅读器多角色听书控制器（与 iOS BookTTSPlayer 共享同一套后端剧本、情绪指令、发音词典与句级时间轴）。
import { el, api, toast } from '../lib.js';
import {
  buildParagraphIndex,
  collectChapterSentences,
  rangeForSentence,
  trackSpeech,
} from './books-core.js';

const RATES = [0.75, 0.8, 0.9, 1.0, 1.1, 1.15, 1.25, 1.5, 1.75, 2.0];
const TTS_HL_KEY = '__hk_tts_active__';
const SILENT_UNLOCK_WAV = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQQAAAAAAA==';
const isIrodoriVoice = (v) => String(v || '').startsWith('irodori:');
const usesIrodori = (m, v) => m === 'irodori-v5' || isIrodoriVoice(v);
const hasJapaneseKana = (t) => /[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\uff66-\uff9f]/.test(String(t || ''));

function inferLang(bookLang, sentences) {
  const sample = (sentences || []).slice(0, 6).map((s) => s.text).join('');
  if (hasJapaneseKana(sample)) return 'ja';
  const raw = String(bookLang || '').toLowerCase();
  if (raw.startsWith('ja') || raw.includes('jp')) return 'ja';
  if (raw.startsWith('en')) return 'en';
  if (/[\u4e00-\u9fff]/.test(sample)) return 'zh';
  return raw.startsWith('zh') ? 'zh' : 'ja';
}

function classifySentenceRoles(sentences) {
  const openers = new Set(['「', '『', '“']);
  const closers = new Set(['」', '』', '”']);
  let openDepth = 0;
  let lastPIdx = null;
  return (sentences || []).map((s) => {
    if (lastPIdx !== s.pIdx) {
      openDepth = 0;
      lastPIdx = s.pIdx;
    }
    if (s.isDialogue) return 'dialogue';
    const trimmed = String(s.text || '').trim();
    const entered = openDepth > 0;
    const startsQuote = Boolean(trimmed && openers.has(trimmed[0]));
    let quotedChars = 0;
    let totalChars = 0;
    for (const ch of trimmed) {
      if (openers.has(ch)) { openDepth += 1; continue; }
      if (closers.has(ch)) { openDepth = Math.max(0, openDepth - 1); continue; }
      totalChars += 1;
      if (openDepth > 0) quotedChars += 1;
    }
    const mostlyQuoted = totalChars > 0 && quotedChars / totalChars >= 0.45;
    return (entered || startsQuote || mostlyQuoted) ? 'dialogue' : 'narration';
  });
}

const DEFAULT_GENERIC_STYLES = new Set(['落ち着いた自然な朗読調', '自然で表現豊かな会話口調']);
const IRODORI_EVENT_TAGS = new Set([
  'pause', 'soft inhalation', 'quick inhalation', 'sharp gasp',
  'soft breathy sigh', 'breathy sigh', 'breathy exhale',
  'soft breathy chuckle', 'soft breathy giggle', 'chuckle', 'giggle', 'sigh', 'gasp',
]);

function sentenceMoodBucket(iroLine, styleCap, emo) {
  const line = String(iroLine || '');
  const style = String(styleCap || '');
  const e = String(emo || '').toLowerCase();
  if (/<whisper>/i.test(line) || e === 'whispering') return 'whisper';
  let tag = '';
  const matches = line.matchAll(/\[([a-z][a-z,\-\s]{2,56})\]/g);
  for (const m of matches) {
    const inner = m[1].trim().toLowerCase().replace(/\s+/g, ' ');
    if (!IRODORI_EVENT_TAGS.has(inner)) { tag = inner; break; }
  }
  const probe = `${tag} ${e}`.toLowerCase();
  if (/whisper|hushed|secret/.test(probe) || /ささや|小声/.test(style)) return 'whisper';
  if (/fluster|sharp|stern|forceful|angry|annoy|urgent|frustrat|exasperat|nervous|hesitant|panic|anxious/.test(probe)
      || /<forceful>/.test(line) || /焦|慌て|鋭く|強く|怒/.test(style)) return 'tense';
  if (/playful|teasing|amused|cheerful|animated|excited|lively|wry|dry|bright|laugh/.test(probe)
      || /軽快|ツッコミ|楽し|元気|呆れ/.test(style)) return 'bright';
  if (/melanchol|sad|weary|lonely|somber|wistful|sorrow|sigh/.test(probe)
      || /切な|寂し|沈ん|ため息/.test(style)) return 'sad';
  if (/warm|gentle|tender|soft|affection|fond|relieved|soothing/.test(probe)
      || /優しい|穏やか|温か/.test(style)) return 'warm';
  if (/calm|measured|flat|deadpan|neutral|quiet|reflective|steady/.test(probe)
      || /落ち着いた|淡々/.test(style)) return 'calm';
  return '';
}

function isEmotionShiftSplit(prevMood, nextMood, curChars) {
  if (!prevMood || !nextMood || prevMood === nextMood || curChars < 65) return false;
  const mild = (prevMood === 'calm' && nextMood === 'warm') || (prevMood === 'warm' && nextMood === 'calm');
  return mild ? curChars >= 140 : true;
}

function buildChunks(sentences, startIdx, {
  model, narratorVoice = '', multiVoice, emotionTags, narration, dialogue,
  sentenceSpeakers, speakerCast, sentenceEmotions, sentenceIrodoriLines, sentenceStyles,
}) {
  if (!sentences.length) return [];
  const safeStart = Math.max(0, Math.min(startIdx, sentences.length - 1));
  const roles = classifySentenceRoles(sentences);
  const anyActorDirector = (m, v) => model !== 'edge-neural' && emotionTags && (narration > 0 || dialogue > 0) && usesIrodori(m, v);
  let turn = 0;
  let lastDlgP = null;
  const fallbackSpk = {};
  for (let i = 0; i < sentences.length; i += 1) {
    const s = sentences[i];
    if (roles[i] !== 'dialogue') { fallbackSpk[s.id] = '旁白'; continue; }
    if (lastDlgP !== null && lastDlgP !== s.pIdx) turn += 1;
    lastDlgP = s.pIdx;
    fallbackSpk[s.id] = turn % 2 === 0 ? '角色 A' : '角色 B';
  }
  const speakerOf = (i) => {
    const s = sentences[i];
    if (!multiVoice) return '旁白';
    return sentenceSpeakers[s.id] || fallbackSpk[s.id] || (roles[i] === 'dialogue' ? '角色 A' : '旁白');
  };
  const voiceForChunk = (spk) => (spk !== '旁白' && multiVoice) ? (speakerCast[spk] || narratorVoice || '') : (narratorVoice || '');
  const roleById = new Map(sentences.map((st, idx) => [st.id, roles[idx]]));
  const joinSents = (arr, chunkUsesDirector) => arr.map((s, idx) => {
    const isDlg = Boolean(s.isDialogue || roleById.get(s.id) === 'dialogue');
    const level = isDlg ? dialogue : narration;
    const iroLine = chunkUsesDirector && level > 0 && sentenceIrodoriLines?.[s.id];
    let txt;
    if (iroLine) {
      txt = iroLine;
    } else {
      const cue = sentenceEmotions[s.id];
      const minimum = cue === 'soft' ? 1 : ['angry', 'laughing', 'excited'].includes(cue) ? 3 : 2;
      const tag = emotionTags && level >= minimum ? cue : '';
      txt = tag ? `[${tag}] ${s.spokenText || s.text}` : (s.spokenText || s.text);
    }
    if (idx === 0) return txt;
    if (arr[idx - 1].pIdx !== s.pIdx) return `\n${txt}`;
    return /^[A-Za-z0-9]/.test(txt) ? ' ' + txt : txt;
  }).join('');
  const pickStyle = (arr, chunkUsesDirector) => {
    if (!chunkUsesDirector || !sentenceStyles) return '';
    let fallback = '';
    for (const s of arr) {
      const st = String(sentenceStyles[s.id] || '').trim();
      if (!st) continue;
      if (!fallback) fallback = st;
      if (!DEFAULT_GENERIC_STYLES.has(st)) return st;
    }
    return fallback;
  };
  const moodOf = (s) => sentenceMoodBucket(sentenceIrodoriLines?.[s.id], sentenceStyles?.[s.id], sentenceEmotions?.[s.id]);

  const out = [];
  let cur = [];
  let curStart = safeStart;
  let curSpk = speakerOf(safeStart);
  let curRole = roles[safeStart];
  let curChars = 0;
  let curMood = '';

  const flush = () => {
    if (!cur.length) return;
    const prev = out[out.length - 1];
    const vOverride = (curSpk !== '旁白' && multiVoice) ? (speakerCast[curSpk] || '') : '';
    const effVoice = vOverride || voiceForChunk(curSpk);
    const chunkUsesDirector = anyActorDirector(model, effVoice);
    const sameSpeakerCont = Boolean(
      prev && prev.speaker === curSpk && (curSpk !== '旁白' || prev.role === curRole) && curChars >= 20
    );
    const actingLevel = emotionTags ? (curRole === 'narration' ? narration : dialogue) : 0;
    out.push({
      sentences: cur,
      startIndex: curStart,
      role: curRole,
      speaker: curSpk,
      // 只要归属到具体角色（无论是开口对白还是该角色的视角旁白/内心想法），都走该角色原声优
      voiceOverride: vOverride,
      joinedText: joinSents(cur, chunkUsesDirector),
      plainText: cur.map((s) => s.spokenText || s.text).join(''),
      styleCaption: pickStyle(cur, chunkUsesDirector),
      actingLevel,
      continuationText: sameSpeakerCont ? prev.plainText.slice(-260) : '',
    });
    cur = [];
    curChars = 0;
    curMood = '';
  };

  for (let i = safeStart; i < sentences.length; i += 1) {
    const s = sentences[i];
    const spk = speakerOf(i);
    const role = roles[i];
    const len = (s.spokenText || s.text).length;
    const sMood = moodOf(s);
    if (!cur.length) {
      cur = [s]; curStart = i; curSpk = spk; curRole = role; curChars = len; curMood = sMood;
      continue;
    }
    const limit = out.length === 0 ? 150 : 240;
    const spkChanged = multiVoice && (role !== curRole || spk !== curSpk);
    const paraBreak = s.pIdx !== cur[cur.length - 1].pIdx && curChars >= Math.min(140, limit - 20);
    const curEffVoice = voiceForChunk(curSpk);
    const moodTurn = anyActorDirector(model, curEffVoice) && isEmotionShiftSplit(curMood, sMood, curChars);
    if (spkChanged || paraBreak || moodTurn || curChars + len > limit || cur.length >= 6) {
      flush();
      cur = [s]; curStart = i; curSpk = spk; curRole = role; curChars = len; curMood = sMood;
    } else {
      cur.push(s); curChars += len;
      if (!curMood && sMood) curMood = sMood;
    }
  }
  flush();
  return out;
}

export function createWebTTSController({
  bookId,
  bookLanguage = 'ja',
  root,
  getBook,
  getView,
  getHere,
  getPrefs,
  setPref,
  onStateChange = () => {},
}) {
  let active = false;
  let playing = false;
  let buffering = false;
  let userTurnedAway = false;
  let slowReplay = false;
  let slowTargetIdx = -1;
  let disposed = false;

  let model = 's3-pro-free';
  let voiceId = '';
  let rate = 1.0;
  let multiVoice = true;
  let emotionTags = true;
  let narration = 2, dialogue = 3, pauseMs = 120;
  let lang = 'ja';

  let voices = [];
  let edgeVoices = [];
  let castPool = [];
  let voicesLoaded = false;

  let chapterIndex = 0;
  let pIndex = null;
  let sentences = [];
  let chunks = [];
  let chunkIdx = 0;
  let sentIdx = 0;
  let activeTimings = [];
  let chapterSpeakers = [];
  let speakerCast = {};
  let sentenceSpeakers = {};
  let prepared = false, uncertain = new Set();
  let sentenceEmotions = {};
  let sentenceIrodoriLines = {};
  let sentenceStyles = {};
  let directorVersion = '';
  let prepStatus = null;
  let prepTimer = 0;
  let autoPrepTriggered = false;
  let scriptLoading = false;
  let prefetchedNextKey = '';
  let pickingSpeaker = '';
  let sheetTab = 'script';
  let sheetOpen = false;
  let activeHlSection = null;
  let playSeq = 0;
  let scriptSeq = 0;
  let loop = false;
  let pausedAtEnd = false;
  let sleepTimer = 0;
  let sleepMinutes = 0;
  let scriptAway = false;
  let opening = 0;
  let progTimer = 0;
  let pauseTimer = 0;

  const audio = new Audio();
  audio.preload = 'auto';
  let previewAudio = null;
  let audioUnlocked = false;
  const prefetchMap = new Map(); // chunkKey -> Promise<{ blob, timings } | null>
  const inFlightKeys = new Set();
  const inFlightControllers = new Map(); // chunkKey -> AbortController
  let activeFetchCtrl = null;

  function unlockAudioElement() {
    if (audioUnlocked) return;
    audioUnlocked = true;
    if (audio.src) return;
    try {
      audio.src = SILENT_UNLOCK_WAV;
      const p = audio.play();
      if (p && typeof p.then === 'function') {
        p.then(() => {
          if (audio.src === SILENT_UNLOCK_WAV) {
            audio.pause();
            audio.removeAttribute('src');
          }
        }).catch(() => {
          audioUnlocked = false;
        });
      }
    } catch {
      audioUnlocked = false;
    }
  }


  function chunkPrefetchKey(chunk) {
    return `${model}|${resolveVoice(chunk)}|a${chunk.actingLevel ?? ''}|${chunk.styleCaption || ''}|${chunk.joinedText}`;
  }

  function interChunkPauseMs(prev, next) {
    if (!prev || !next) return 0;
    if (prev.speaker !== next.speaker || prev.role !== next.role) {
      return pauseMs;
    }
    const prevP = prev.sentences[prev.sentences.length - 1]?.pIdx;
    const nextP = next.sentences[0]?.pIdx;
    if (prevP !== undefined && nextP !== undefined && prevP !== nextP) {
      return prev.role === 'narration' ? 260 : 160;
    }
    return prev.role === 'narration' ? 80 : 0;
  }

  function clearPrefetch() {
    for (const ctrl of inFlightControllers.values()) {
      try { ctrl.abort(); } catch { /* ignore */ }
    }
    inFlightControllers.clear();
    if (activeFetchCtrl) {
      try { activeFetchCtrl.abort(); } catch { /* ignore */ }
      activeFetchCtrl = null;
    }
    prefetchMap.clear();
    inFlightKeys.clear();
  }

  function resolveVoice(chunk) {
    const isEdge = model === 'edge-neural';
    if (isEdge) {
      const primary = voiceId.endsWith('Neural') ? voiceId : (lang === 'ja' ? 'ja-JP-NanamiNeural' : (lang === 'zh' ? 'zh-CN-XiaoxiaoNeural' : 'en-US-AvaMultilingualNeural'));
      if (!multiVoice || chunk.role !== 'dialogue') return primary;
      if (chunk.voiceOverride && chunk.voiceOverride.endsWith('Neural')) return chunk.voiceOverride;
      const pool = (lang === 'ja' ? ['ja-JP-KeitaNeural', 'ja-JP-NanamiNeural'] : ['zh-CN-YunxiNeural', 'zh-CN-XiaoyiNeural', 'zh-CN-YunjianNeural']).filter((v) => v !== primary);
      if (!pool.length) return primary;
      let h = 0;
      for (const ch of chunk.speaker) h = (h * 31 + ch.charCodeAt(0)) | 0;
      return pool[Math.abs(h) % pool.length];
    }
    const primary = voiceId.endsWith('Neural') ? '' : voiceId;
    if (!multiVoice) return primary;
    if (chunk.voiceOverride && !chunk.voiceOverride.endsWith('Neural')) return chunk.voiceOverride;
    if (chunk.role !== 'dialogue') return primary;
    const fallbackPool = lang === 'ja'
      ? (usesIrodori(model, primary)
        ? ['irodori:sup_female_young', 'irodori:sup_male_teen', 'irodori:sup_female_gentle', 'irodori:sup_male_calm']
        : ['ccdb58867c584a329a38a7bf44243b73', '297a6fd278df47c3b9da9bfdf55ac89a', 'fb8007507aee4f568cba0fc10c8faa7d', '45c5d3723c9c42f598e4776dcfd5f02d'])
      : ['c5c17c9709384ba9a4b294662a2af0b1', 'e3eadb0f35df4c4b98cf0e4e1c6b302a', '79b9954c15f24deeab2319ec5f44f3b0'];
    const pool = [...castPool.filter((v) => v && !v.endsWith('Neural') && v !== primary), ...fallbackPool.filter((v) => v !== primary)];
    if (!pool.length) return primary;
    let h = 0;
    for (const ch of chunk.speaker) h = (h * 31 + ch.charCodeAt(0)) | 0;
    return pool[Math.abs(h) % pool.length];
  }

  async function ensureVoices() {
    if (voicesLoaded) return;
    const p = getPrefs();
    narration = p.ttsNarration;
    dialogue = p.ttsDialogue;
    pauseMs = p.ttsPauseMs;
    try {
      const res = await api('/api/books/tts/voices');
      voices = Array.isArray(res?.voices) ? res.voices : [];
      edgeVoices = Array.isArray(res?.edge_voices) ? res.edge_voices : [];
      const defs = res?.defaults || {};
      castPool = Array.isArray(defs.cast_pool) ? defs.cast_pool : [];
      const prof = defs[lang] || {};
      const unconfigured = !p.ttsVoice && (!p.ttsModel || p.ttsModel === 's3-pro-free');
      if (unconfigured && (prof.voice || prof.model)) {
        model = prof.model || 's3-pro-free';
        voiceId = prof.voice || '';
        rate = Number(prof.rate) || 1.0;
        multiVoice = prof.multi_voice !== false;
        emotionTags = p.ttsEmotionTags && prof.emotion_tags !== false;
      } else {
        model = p.ttsModel || 's3-pro-free';
        voiceId = p.ttsVoice || '';
        rate = Number(p.ttsRate) || 1.0;
        multiVoice = p.ttsMultiVoice !== false;
        emotionTags = p.ttsEmotionTags !== false;
      }
      voicesLoaded = true;
    } catch { /* ignore */ }
  }

  async function fetchChunkAudio(chunk, signal = null) {
    const sentTexts = chunk.sentences.map((s) => s.spokenText || s.text);
    const vId = resolveVoice(chunk);
    const body = { text: chunk.joinedText, sentences: sentTexts, lang, model };
    if (vId) body.reference_id = vId;
    if (usesIrodori(model, vId)) {
      if (chunk.styleCaption) body.style_caption = chunk.styleCaption;
      if (chunk.continuationText) body.continuation_text = chunk.continuationText;
      if (typeof chunk.actingLevel === 'number') body.acting_level = chunk.actingLevel;
      if (chunk.role) body.role = chunk.role;
    }
    const res = await fetch(`/api/books/${bookId}/tts/synthesize`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'audio/mpeg' },
      body: JSON.stringify(body),
      signal: signal || undefined,
    });
    if (!res.ok) throw new Error(`合成失败 (${res.status})`);
    const blob = await res.blob();
    let timings = [];
    try {
      const raw = res.headers.get('X-TTS-Timings');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) timings = parsed.filter((x) => Array.isArray(x) && x.length === 2);
      }
    } catch { timings = []; }
    return { blob, timings };
  }

  let advanceSpeech, spokenCount = 0;
  function tintScript() {
    if (!sheetOpen || sheetTab !== 'script') return;
    const label = sheet.querySelector('.is-active .bk-tts-line-txt');
    if (!label || label.dataset.count === String(spokenCount)) return;
    const chars = Array.from(sentences[sentIdx].text);
    label.dataset.count = String(spokenCount);
    label.replaceChildren(el('span', {style:'color:var(--bk-accent, #c37a1e)'}, chars.slice(0, spokenCount).join('')), chars.slice(spokenCount).join(''));
  }

  function clearHighlight() {
    advanceSpeech = null;
    spokenCount = 0;
    const v = getView();
    if (activeHlSection !== null && v?.renderer?.getContents) {
      for (const c of v.renderer.getContents()) {
        try { c.overlayer?.remove?.(TTS_HL_KEY); } catch { /* ignore */ }
      }
    }
    activeHlSection = null;
  }

  function highlightSentence(sent, { autoTurn = true } = {}) {
    const v = getView();
    if (!v || !sent) return false;
    const target = v.renderer.getContents().find(c => c.index === chapterIndex);
    if (!target?.doc) return false;
    if (pIndex?.doc !== target.doc || (pIndex.paragraphs?.[0]?.el && !pIndex.paragraphs[0].el.isConnected)) {
      pIndex = buildParagraphIndex(target.doc);
    }
    let range = rangeForSentence(pIndex, sent);
    if (range && range.startContainer && !range.startContainer.isConnected) {
      pIndex = buildParagraphIndex(target.doc);
      range = rangeForSentence(pIndex, sent);
    }
    if (!range) return false;
    clearHighlight();
    if (target.overlayer) {
      advanceSpeech = trackSpeech(target.overlayer, TTS_HL_KEY, pIndex, sent, range);
      activeHlSection = target.index;
    }
    // Foliate's view.goTo accepts a CFI or href. The renderer accepts a DOM Range.
    const visible = v.lastLocation?.range;
    if (autoTurn && (visible?.startContainer.ownerDocument !== target.doc ||
        visible.comparePoint(range.startContainer, range.startOffset) !== 0)) {
      void v.renderer.scrollToAnchor(range);
    }
    return true;
  }

  async function returnToSpeech() {
    const v = getView();
    if (!v) return;
    if (!v.renderer.getContents().some(c => c.index === chapterIndex)) {
      await v.goTo(chapterIndex);
    }
    if (!active || disposed) return;
    if (!highlightSentence(sentences[sentIdx])) {
      toast('未找到朗读位置', 'error');
      return;
    }
    userTurnedAway = false;
    render();
  }

  function rebuildChunks(fromIdx, { keepCurrent = false } = {}) {
    if (!sentences.length) { chunks = []; return; }
    const opts = {
      model,
      narratorVoice: voiceId,
      multiVoice,
      narration, dialogue,
      emotionTags: model !== 'edge-neural' && emotionTags,
      sentenceSpeakers,
      speakerCast,
      sentenceEmotions,
      sentenceIrodoriLines,
      sentenceStyles,
    };
    if (keepCurrent && chunks[chunkIdx]) {
      const cur = chunks[chunkIdx];
      const nextStart = cur.startIndex + cur.sentences.length;
      const tail = nextStart < sentences.length ? buildChunks(sentences, nextStart, opts) : [];
      chunks = [...chunks.slice(0, chunkIdx + 1), ...tail];
      const keepKeys = new Set();
      for (let i = chunkIdx + 1; i < Math.min(chunks.length, chunkIdx + 7); i += 1) {
        keepKeys.add(chunkPrefetchKey(chunks[i]));
      }
      for (const k of Array.from(prefetchMap.keys())) {
        if (!keepKeys.has(k)) {
          const ctrl = inFlightControllers.get(k);
          if (ctrl) { try { ctrl.abort(); } catch { /* ignore */ } inFlightControllers.delete(k); }
          prefetchMap.delete(k); inFlightKeys.delete(k);
        }
      }
      if (playing) prefetchNext(chunkIdx);
    } else {
      clearPrefetch();
      activeTimings = [];
      if (audio.src) URL.revokeObjectURL(audio.src);
      audio.removeAttribute('src');
      chunks = buildChunks(sentences, fromIdx, opts);
      chunkIdx = 0;
    }
  }

  function prefetchNext(afterIdx) {
    const charsPerSec = (lang === 'ja' ? 5.2 : 4.6) * Math.max(0.75, rate);
    const windowTargets = [];
    let bufferedSec = 0;
    for (let step = 1; step <= 8; step += 1) {
      const idx = afterIdx + step;
      if (!chunks[idx]) break;
      windowTargets.push(chunks[idx]);
      bufferedSec += Math.max(12, chunks[idx].joinedText.length) / charsPerSec;
      if (windowTargets.length >= 3 && bufferedSec >= 45) break;
    }
    // 保留同一发言者 Continuation 顺序依赖；不依赖前块的段允许 2 路并发预取，避免连续短句被串行阻塞
    const isIrodoriStream = lang === 'ja' && (usesIrodori(model, voiceId) || windowTargets.some((ck) => isIrodoriVoice(resolveVoice(ck))));
    const maxConcurrent = isIrodoriStream ? 2 : (model === 'edge-neural' ? 2 : 3);
    const keepKeys = new Set(windowTargets.map((ck) => chunkPrefetchKey(ck)));
    for (const k of Array.from(prefetchMap.keys())) {
      if (!keepKeys.has(k)) {
        const ctrl = inFlightControllers.get(k);
        if (ctrl) { try { ctrl.abort(); } catch { /* ignore */ } inFlightControllers.delete(k); }
        prefetchMap.delete(k); inFlightKeys.delete(k);
      }
    }
    for (let i = 0; i < windowTargets.length; i += 1) {
      const target = windowTargets[i];
      const key = chunkPrefetchKey(target);
      if (prefetchMap.has(key)) continue;
      if (isIrodoriStream && target.continuationText && i > 0 && inFlightKeys.has(chunkPrefetchKey(windowTargets[i - 1]))) {
        continue;
      }
      if (inFlightKeys.size >= maxConcurrent) break;
      inFlightKeys.add(key);
      const ctrl = new AbortController();
      inFlightControllers.set(key, ctrl);
      const p = fetchChunkAudio(target, ctrl.signal)
        .catch(() => null)
        .finally(() => {
          inFlightControllers.delete(key);
          inFlightKeys.delete(key);
          if (active && playing && !disposed) prefetchNext(chunkIdx);
        });
      prefetchMap.set(key, p);
    }
  }

  function prefetchNextChapterScriptIfNeeded() {
    if (!active || !multiVoice || sentences.length < 8 || sentIdx < Math.floor(sentences.length / 2)) return;
    const nextCh = chapterIndex + 1;
    const key = `${bookId}:${nextCh}:${model}`;
    if (prefetchedNextKey === key) return;
    prefetchedNextKey = key;
    void api(`/api/books/${bookId}/tts/script`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chapter_index: nextCh, lang, model, narrator_voice: voiceId, sentences: [], refresh: false }),
    }).catch(() => {});
  }

  function applyScriptResult(res, mergePartial, openingScript) {
    if (!res) return;
    prepared = res.mode === 'prepared';
    directorVersion = String(res.director_version || '');
    uncertain = new Set(res.uncertain || []);
    if (res.cast && Object.keys(res.cast).length) {
      speakerCast = mergePartial ? { ...speakerCast, ...res.cast } : { ...res.cast };
    }
    if (mergePartial) {
      const byName = new Map(chapterSpeakers.map((s) => [s.name, s]));
      for (const s of res.speakers || []) byName.set(s.name, s);
      chapterSpeakers = Array.from(byName.values()).sort((a, b) => (b.line_count || 0) - (a.line_count || 0));
      for (const [k, v] of Object.entries(res.assignments || {})) sentenceSpeakers[Number(k)] = v;
      for (const [k, v] of Object.entries(res.emotions || {})) sentenceEmotions[Number(k)] = v;
      for (const [k, v] of Object.entries(res.irodori_lines || {})) sentenceIrodoriLines[Number(k)] = v;
      for (const [k, v] of Object.entries(res.style_captions || {})) sentenceStyles[Number(k)] = v;
    } else {
      chapterSpeakers = Array.isArray(res.speakers) ? res.speakers : [];
      sentenceSpeakers = {};
      for (const [k, v] of Object.entries(res.assignments || {})) sentenceSpeakers[Number(k)] = v;
      sentenceEmotions = {};
      for (const [k, v] of Object.entries(res.emotions || {})) sentenceEmotions[Number(k)] = v;
      sentenceIrodoriLines = {};
      for (const [k, v] of Object.entries(res.irodori_lines || {})) sentenceIrodoriLines[Number(k)] = v;
      sentenceStyles = {};
      for (const [k, v] of Object.entries(res.style_captions || {})) sentenceStyles[Number(k)] = v;
    }
    rebuildChunks(sentIdx, { keepCurrent: !openingScript });
    if (sheetOpen && sheetTab === 'cast') renderSheet();
    if (sheetOpen && sheetTab === 'script') updateScriptLabels();
    render();
  }

  function stopPrepPolling() {
    if (prepTimer) { clearInterval(prepTimer); prepTimer = 0; }
  }

  async function refreshPrepStatus({ autoStart = false } = {}) {
    if (!active || disposed || lang !== 'ja') return;
    try {
      const prevDirected = new Set(prepStatus?.directed_chapter_indices || []);
      const prevVoices = prepStatus?.voices_bound_count || 0;
      const st = await api(`/api/books/${bookId}/tts/prepare`);
      if (disposed || !active) return;
      prepStatus = st;
      const nowDirected = new Set(st?.directed_chapter_indices || []);
      const curChNewlyReady = nowDirected.has(chapterIndex) && !prevDirected.has(chapterIndex);
      const voicesNewlyReady = (st?.voices_bound_count || 0) > prevVoices;
      if (voicesNewlyReady) {
        voicesLoaded = false;
        await ensureVoices();
      }
      if (curChNewlyReady || voicesNewlyReady) {
        void loadScript(false);
      }
      if (autoStart && !autoPrepTriggered && !st?.running) {
        const hasWeak = Array.isArray(st?.weak_chapters) && st.weak_chapters.length > 0;
        const needScript = ((st?.chapters_total || 0) > 0 && (st?.chapters_directed || 0) < (st?.chapters_total || 0)) || hasWeak;
        const needVoices = st?.voices_status === 'pending' && st?.irodori_online;
        if (needScript || needVoices) {
          autoPrepTriggered = true;
          void triggerDramaPrep({ silent: true });
          return;
        }
      }
      if (st?.running && !prepTimer) {
        prepTimer = setInterval(() => { void refreshPrepStatus({ autoStart: false }); }, 5000);
      } else if (!st?.running) {
        stopPrepPolling();
      }
      if (sheetOpen && sheetTab === 'cast') renderSheet();
    } catch { /* ignore */ }
  }

  async function triggerDramaPrep({ forceVoices = false, forceScript = false, silent = false } = {}) {
    if (disposed || lang !== 'ja') return;
    try {
      const st = await api(`/api/books/${bookId}/tts/prepare`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ priority_chapter: chapterIndex, force_voices: forceVoices, force_script: forceScript }),
      });
      if (disposed) return;
      prepStatus = st;
      if (!silent) toast(st?.started ? '已在后台自动准备原声与顶配台本' : '顶配准备已在后台运行中');
      if (st?.running && !prepTimer) {
        prepTimer = setInterval(() => { void refreshPrepStatus({ autoStart: false }); }, 5000);
      }
      if (sheetOpen && sheetTab === 'cast') renderSheet();
    } catch (err) {
      if (!silent) toast(err?.message || '启动满配准备失败', 'error');
    }
  }

  async function loadScript(refresh = false, ready = null) {
    const wantEmotionScript = emotionTags && model !== 'edge-neural' && (narration > 0 || dialogue > 0);
    if (!active || (!multiVoice && !wantEmotionScript) || !sentences.length) return;
    const seq = ++scriptSeq;
    const ch = chapterIndex;
    const payloadSents = sentences.map((s) => ({
      id: s.id, p_idx: s.pIdx, text: String(s.text || '').slice(0, 400), is_dialogue: Boolean(s.isDialogue),
    }));
    scriptLoading = true;
    render();
    try {
      if (!refresh && sentences.length > 36) {
        const focusId = sentences[sentIdx]?.id ?? sentences[0]?.id ?? 0;
        const fast = await api(`/api/books/${bookId}/tts/script`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            chapter_index: ch, lang, model, narrator_voice: voiceId,
            sentences: payloadSents, refresh: false, window_only: true, focus_start_id: focusId,
          }),
        });
        if (disposed || seq !== scriptSeq || chapterIndex !== ch) return;
        if (!fast?.partial) scriptLoading = false;
        applyScriptResult(fast, Boolean(fast?.partial), Boolean(ready));
        ready?.();
        ready = null;
        if (!fast?.partial) return;
      }
      const full = await api(`/api/books/${bookId}/tts/script`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chapter_index: ch, lang, model, narrator_voice: voiceId,
          sentences: payloadSents, refresh, window_only: false,
        }),
      });
      if (disposed || seq !== scriptSeq || chapterIndex !== ch) return;
      scriptLoading = false;
      applyScriptResult(full, false, Boolean(ready));
    } catch {
      if (seq === scriptSeq) { scriptLoading = false; render(); }
    } finally {
      if (seq === scriptSeq) ready?.();
    }
  }

  function syncSentence(idx) {
    if (!sentences[idx]) return;
    sentIdx = idx;
    highlightSentence(sentences[idx], { autoTurn: !userTurnedAway });
    prefetchNextChapterScriptIfNeeded();
    render();
  }

  async function playCurrentChunk(initialOff = 0) {
    pausedAtEnd = false;
    if (previewAudio) { previewAudio.pause(); previewAudio = null; }
    const seq = ++playSeq;
    clearInterval(progTimer);
    clearTimeout(pauseTimer);
    if (!active || !playing || !chunks[chunkIdx]) return;
    const ck = chunks[chunkIdx];
    const ckKey = chunkPrefetchKey(ck);
    const off = Math.max(0, Math.min(initialOff, ck.sentences.length - 1));
    buffering = true;
    syncSentence(ck.startIndex + off);

    try {
      let data = null;
      if (prefetchMap.has(ckKey)) {
        const p = prefetchMap.get(ckKey);
        prefetchMap.delete(ckKey);
        data = await p;
      }
      if (!data) {
        if (activeFetchCtrl) { try { activeFetchCtrl.abort(); } catch { /* ignore */ } }
        activeFetchCtrl = new AbortController();
        data = await fetchChunkAudio(ck, activeFetchCtrl.signal);
        activeFetchCtrl = null;
      }
      if (disposed || seq !== playSeq || !active || !playing) return;
      buffering = false;
      activeTimings = data.timings.length === ck.sentences.length ? data.timings : [];
      if (audio.src) URL.revokeObjectURL(audio.src);
      audio.src = URL.createObjectURL(data.blob);
      audio.playbackRate = slowReplay ? Math.min(rate, 0.8) : rate;
      if (off > 0 && activeTimings[off]) audio.currentTime = activeTimings[off][0] / 1000;
      await audio.play();
      if (seq !== playSeq || !playing) return;
      prefetchNext(chunkIdx);
      render();

    } catch (err) {
      if (err?.name === 'AbortError' || seq !== playSeq) return;
      buffering = false;
      playing = false;
      toast(err?.message || '听书暂不可用', 'error');
      render();
    }
  }

  audio.addEventListener('playing', () => {
    clearInterval(progTimer);
    progTimer = setInterval(() => {
      if (!playing || !chunks[chunkIdx] || audio.paused) return;
      const ms = audio.currentTime * 1000;
      const ts = activeTimings.length === chunks[chunkIdx].sentences.length
        ? activeTimings
        : (() => {
          const d = (audio.duration || 1) * 1000;
          const n = chunks[chunkIdx].sentences.length;
          return chunks[chunkIdx].sentences.map((_, i) => [d * i / n, d * (i + 1) / n]);
        })();
      let hit = ts.length - 1;
      for (let i = 0; i < ts.length; i += 1) { if (ms < ts[i][1]) { hit = i; break; } }
      const globalIdx = chunks[chunkIdx].startIndex + hit;
      if (globalIdx !== sentIdx) {
        if (loop && globalIdx > sentIdx) {
          audio.currentTime = ts[sentIdx - chunks[chunkIdx].startIndex][0] / 1000;
          return;
        }
        if (slowReplay && globalIdx !== slowTargetIdx) {
          slowReplay = false;
          slowTargetIdx = -1;
          audio.playbackRate = rate;
        }
        syncSentence(globalIdx);
      }
      const [start, end] = ts[hit];
      const fraction = Math.min(1, Math.max(0, (ms - start) / Math.max(1, end - start)));
      advanceSpeech?.(fraction);
      const n = Array.from(sentences[sentIdx].text).length;
      spokenCount = Math.min(n, 1 + Math.floor(fraction * n));
      tintScript();
    }, 100);
  });
  audio.addEventListener('pause', () => clearInterval(progTimer));

  audio.addEventListener('ended', () => {
    clearInterval(progTimer);
    clearTimeout(pauseTimer);
    if (!active || !playing || buffering || audio.src === SILENT_UNLOCK_WAV) return;
    if (loop) { jumpTo(sentIdx, slowReplay); return; }
    if (slowReplay) { slowReplay = false; slowTargetIdx = -1; }
    if (chunkIdx + 1 < chunks.length) {
      const pauseMs = interChunkPauseMs(chunks[chunkIdx], chunks[chunkIdx + 1]);
      activeTimings = [];
      chunkIdx += 1;
      if (pauseMs > 0) {
        pauseTimer = setTimeout(() => {
          if (active && playing && !disposed) void playCurrentChunk(0);
        }, pauseMs);
      } else {
        void playCurrentChunk(0);
      }
    } else {
      if (sleepMinutes === -1) { sleepMinutes = 0; pausedAtEnd = true; pausePlayback(); }
      else void advanceNextChapter();
    }
  });

  async function advanceNextChapter() {
    const v = getView();
    if (!v || !active) return;
    let nextCh = chapterIndex + 1;
    const seq = playSeq;
    const totalSecs = v.book?.sections?.length || 999999;
    try {
      for (let hop = 0; hop < 4 && nextCh < totalSecs; hop += 1, nextCh += 1) {
        await v.goTo(nextCh);
        await new Promise((r) => setTimeout(r, 260));
        if (!active || disposed || !playing || playSeq !== seq) return;
        const curDoc = v.renderer?.getContents?.()?.find((c) => c.index === nextCh)?.doc;
        if (curDoc) {
          const probed = collectChapterSentences(curDoc, buildParagraphIndex(curDoc));
          if (probed.length) {
            await startAtChapter({ fromTop: true });
            return;
          }
        }
      }
      if (nextCh >= totalSecs) { stop(); return; }
      toast('后续页面没有可朗读的正文', 'error');
      playing = false;
      render();
    } catch {
      playing = false;
      render();
    }
  }

  async function startAtChapter({ fromTop = false, matchQuote = '', matchPIdx = null } = {}) {
    const v = getView();
    const contents = v?.renderer?.getContents?.() || [];
    const curIdx = getHere()?.chapterIndex ?? contents[0]?.index ?? 0;
    const item = contents.find((c) => c.index === curIdx) || contents[0];
    if (!item?.doc) {
      if (active) stop();
      toast('当前章节还在加载', 'error');
      return;
    }
    const index = buildParagraphIndex(item.doc);
    const lines = collectChapterSentences(item.doc, index);
    if (!lines.length) {
      if (active) stop();
      toast('这一章没有可朗读的正文', 'error');
      return;
    }
    const request = ++opening;
    lang = inferLang(bookLanguage, lines);
    await ensureVoices();
    if (disposed || request !== opening) return;
    ++playSeq;
    clearTimeout(pauseTimer);
    audio.pause();
    chapterIndex = item.index;
    pIndex = index;
    sentences = lines;
    scriptAway = false;
    let startIdx = 0;
    if (!fromTop && !matchQuote && matchPIdx === null) {
      const visible = v.lastLocation?.range;
      if (visible?.startContainer?.ownerDocument === item.doc) {
        const first = lines.findIndex(line => {
          const r = rangeForSentence(index, line);
          return r && r.comparePoint(visible.startContainer, visible.startOffset) <= 0;
        });
        if (first >= 0) startIdx = first;
      }
    }
    chapterSpeakers = [];
    prepared = false; directorVersion = ''; uncertain.clear();
    sentenceSpeakers = {};
    sentenceEmotions = {};
    sentenceIrodoriLines = {};
    sentenceStyles = {};
    prefetchedNextKey = '';
    userTurnedAway = false;
    slowReplay = false;
    slowTargetIdx = -1;

    if (!fromTop && (matchQuote || matchPIdx !== null)) {
      const q = String(matchQuote || '').trim().slice(0, 24);
      const found = sentences.findIndex((s) => (matchPIdx === null || s.pIdx === matchPIdx) && q && s.text.includes(q));
      if (found >= 0) startIdx = found;
      else if (matchPIdx !== null) {
        const byP = sentences.findIndex((s) => s.pIdx >= matchPIdx);
        if (byP >= 0) startIdx = byP;
      }
    }
    active = true;
    playing = true;
    sentIdx = startIdx;
    rebuildChunks(startIdx);
    onStateChange({ active: true });
    if (sheetOpen) renderSheet();
    render();
    const wantEmotionScript = emotionTags && model !== 'edge-neural' && (narration > 0 || dialogue > 0);
    if ((multiVoice && lines[startIdx].isDialogue) || ((multiVoice || wantEmotionScript) && wantEmotionScript)) {
      // Resolve the first window before synthesizing the opening chunk with a guessed voice or missing acting.
      buffering = true;
      render();
      const seq = playSeq;
      void loadScript(false, () => {
        if (playing && seq === playSeq) void playCurrentChunk(0);
      });
    } else {
      void playCurrentChunk(0);
      if (multiVoice && lines.some(s => s.isDialogue)) void loadScript(false);
    }
    if (lang === 'ja') void refreshPrepStatus({ autoStart: true });
  }

  function jumpTo(idx, slow = false) {
    if (!active || !sentences.length) return;
    if (previewAudio) { previewAudio.pause(); previewAudio = null; }
    const safe = Math.max(0, Math.min(idx, sentences.length - 1));
    pausedAtEnd = false;
    slowReplay = slow; slowTargetIdx = slow ? safe : -1;
    audio.playbackRate = slow ? Math.min(rate, 0.8) : rate;
    scriptAway = false;
    userTurnedAway = false;
    const ck = chunks[chunkIdx];
    if (ck && safe >= ck.startIndex && safe < ck.startIndex + ck.sentences.length && activeTimings[safe - ck.startIndex]) {
      audio.currentTime = activeTimings[safe - ck.startIndex][0] / 1000;
      syncSentence(safe);
      if (!playing || audio.paused) { playing = true; resumeAudio(); render(); }
      return;
    }
    audio.pause();
    clearInterval(progTimer);
    clearTimeout(pauseTimer);
    rebuildChunks(safe);
    playing = true;
    void playCurrentChunk(0);
  }

  function pausePlayback() {
    ++playSeq;
    ++opening;
    playing = buffering = false;
    clearTimeout(pauseTimer);
    audio.pause();
    render();
  }

  function togglePause() {
    if (playing) { pausePlayback(); return; }
    playing = true;
    if (pausedAtEnd) void advanceNextChapter();
    else if (audio.src && !audio.ended) resumeAudio();
    else void playCurrentChunk(0);
    render();
  }

  function resumeAudio() {
    previewAudio?.pause();
    const seq = playSeq;
    void audio.play().catch(() => {
      if (seq !== playSeq) return;
      pausePlayback();
      toast('无法继续播放，请重新选句', 'error');
    });
  }

  function stop() {
    ++opening;
    clearTimeout(sleepTimer);
    sleepMinutes = 0;
    loop = pausedAtEnd = false;
    playSeq += 1; scriptSeq += 1;
    clearInterval(progTimer);
    clearTimeout(pauseTimer);
    stopPrepPolling();
    audio.pause();
    if (audio.src) URL.revokeObjectURL(audio.src);
    audio.removeAttribute('src');
    if (previewAudio) { previewAudio.pause(); previewAudio = null; }
    clearPrefetch();
    clearHighlight();
    active = false; playing = false; buffering = false;
    sheetOpen = false; pickingSpeaker = '';
    userTurnedAway = false;
    onStateChange({ active: false });
    render();
  }

  function reloadFromCurrent() {
    if (!active || !sentences.length) return;
    audio.pause();
    clearInterval(progTimer);
    clearTimeout(pauseTimer);
    rebuildChunks(sentIdx);
    if (playing) void playCurrentChunk(0);
    else render();
  }

  function voiceLabel(vid) {
    const pool = model === 'edge-neural' ? edgeVoices : voices;
    const hit = pool.find((v) => v.reference_id === vid || v.id === vid);
    return hit ? hit.name : (vid ? vid.slice(0, 8) : '默认声线');
  }

  // Rank public samples locally. Only language and broad voice category leave the reader.
  const catalogs = new Map();
  function suggestVoices(body) {
    const role = pickingSpeaker;
    const tag = role ? 'character-voice' : 'narration';
    const actor = chapterSpeakers.find(s => s.name === role)?.voice_actor;
    const url = `/api/books/tts/catalog?lang=${lang}&tag=${tag}&limit=30` +
      (actor ? '&q=' + encodeURIComponent(actor) : '');
    const group = el('div', {}, el('small', {}, '正在找适合这本书的声线…'));
    body.append(group);
    if (!catalogs.has(url)) catalogs.set(url, api(url));
    catalogs.get(url).then(result => {
      if (!group.isConnected) return;
      const dialogue = sentences.filter(s => s.isDialogue).length / sentences.length;
      const traits = role || dialogue >= 0.3
        ? ['conversational', 'expressive', 'friendly', 'storytelling']
        : ['calm', 'measured', 'clear', 'warm', 'storytelling'];
      const known = new Set(voices.map(v => v.reference_id));
      const ranked = [];
      for (const v of result.voices || []) {
        if (!v.reference_id || known.has(v.reference_id) || !v.sample_audio) continue;
        known.add(v.reference_id);
        const match = role && v.name.includes(role);
        if (actor && !match && !(v.name + ' ' + v.description).includes(actor)) continue;
        const score = traits.filter(t => v.tags?.includes(t)).length + (match ? 10 : 0);
        ranked.push({ v, score });
      }
      const top = ranked.sort((a, b) => b.score - a.score).slice(0, 3);
      if (!top.length) { group.remove(); return; }
      group.replaceChildren(el('small', {}, role ? '角色推荐 · Fish Audio' : '本书推荐 · Fish Audio'));
      for (const {v} of top) group.append(voiceRow(v, true));
      if (body.children.length > 2) group.append(el('small', {}, '我的声线'));
    }).catch(() => {
      catalogs.delete(url);
      group.replaceChildren(el('small', {}, '暂时无法获取 Fish 推荐'));
    });
  }

  function voiceRow(v, suggested = false) {
    const vid = v.reference_id || '';
    const selected = (pickingSpeaker ? speakerCast[pickingSpeaker] : voiceId) === vid;
    const row = el('div', { class: `bk-tts-voice-row${selected ? ' is-selected' : ''}` });
    async function choose(saveOnly = false) {
      const speaker = pickingSpeaker;
      const engine = model;
      row.querySelectorAll('button').forEach(b => { b.disabled = true; });
      try {
        if (suggested) {
          const result = await api('/api/books/tts/voices', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reference_id: vid, name: v.name, lang: v.lang, description: v.description }),
          });
          voices = result.voices;
          if (!row.isConnected) return;
        }
        if (!saveOnly && speaker) {
          await api(`/api/books/${bookId}/tts/cast`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: engine, speaker, voice_id: vid }),
          });
          if (engine !== model) return;
          speakerCast[speaker] = vid;
          reloadFromCurrent();
          if (!row.isConnected) return;
          pickingSpeaker = '';
          sheetTab = 'cast';
        } else if (!saveOnly) {
          let switchedModel = false;
          if (isIrodoriVoice(vid) && model !== 'irodori-v5') {
            model = 'irodori-v5';
            setPref('ttsModel', 'irodori-v5');
            switchedModel = true;
          }
          if (voiceId !== vid || switchedModel) {
            voiceId = vid;
            setPref('ttsVoice', vid);
            reloadFromCurrent();
          }
        }
        renderSheet();
      } catch {
        toast('声线保存失败', 'error');
      } finally {
        row.querySelectorAll('button').forEach(b => { b.disabled = false; });
      }
    }
    row.append(el('button', {
      type: 'button', class: 'bk-tts-voice-main', onclick: () => choose(),
    }, el('strong', {}, v.name), v.description ? el('span', {}, v.description) : null));
    if (vid) row.append(el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => playPreview(v) }, '试听'));
    if (suggested) row.append(el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => choose(true) }, '收藏'));
    return row;
  }

  function playPreview(v) {
    if (previewAudio) { previewAudio.pause(); previewAudio = null; }
    const url = (v.sample_audio?.startsWith('/') && v.sample_audio) || (model === 'edge-neural'
      ? `/api/books/tts/preview?model=edge-neural&voice=${encodeURIComponent(v.reference_id || v.id)}`
      : (v.reference_id ? `/api/books/tts/preview?model=fish-audio&voice=${encodeURIComponent(v.reference_id)}` : ''));
    if (!url) return;
    if (playing) pausePlayback();
    previewAudio = new Audio(url);
    void previewAudio.play().catch(() => toast('试听加载失败', 'error'));
  }

  // 阅读页和听书页共用底部播放控制。
  const followPill = el('div', { class: 'bk-tts-follow', hidden: true });
  const sheet = el('div', { class: 'bk-tts-sheet', hidden: true, role: 'dialog', 'aria-label': '听书台本与角色' });
  const bar = el('div', { class: 'bk-tts-bar', hidden: true, role: 'region', 'aria-label': '听书控制条' });
  root.append(followPill, sheet, bar);

  const back = el('button', { type: 'button', class: 'bk-btn', hidden: true, onclick: () => {
    back.hidden = true; scriptAway = false; syncScript();
  } }, '回到当前句');
  const tabs = [['script','听书'], ['cast','角色'], ['voices','声线'], ['options','播放']].map(([id,label]) =>
    el('button', { type: 'button', class: 'bk-cog-tab', 'data-tab': id, onclick: () => {
      if (sheetTab === id) return;
      sheetTab = id; pickingSpeaker = ''; renderSheet();
    } }, label));
  const head = el('div', { class: 'bk-tts-sheet-head' },
    el('div', { class: 'bk-cog-tabs' }, tabs), back,
    el('button', { type: 'button', class: 'bk-btn', onclick: () => { sheetOpen = false; renderSheet(); } }, '收起'));
  const seek = el('input', { type: 'range', class: 'bk-tts-seek', min: 0,
    'aria-label': '本章朗读进度', onchange: e => jumpTo(Number(e.target.value)) });
  const chapter = el('span');
  const pane = el('div', { class: 'bk-tts-pane' }, head);

  function updateScriptLabels() {
    const roles = classifySentenceRoles(sentences);
    for (const [i, row] of pane.querySelectorAll('.bk-tts-line').entries()) {
      const s = sentences[i];
      const speaker = sentenceSpeakers[s.id] || (roles[i] === 'dialogue' ? '角色' : '旁白');
      const label = row.firstChild;
      label.hidden = !multiVoice || (!prepared && speaker === '旁白');
      const tagText = (directorVersion && roles[i] !== 'dialogue' && speaker !== '旁白') ? `${speaker} · 心声` : speaker;
      label.textContent = tagText + (uncertain.has(s.id) ? ' · 存疑' : '');
    }
  }

  function renderSheet() {
    previewAudio?.pause();
    sheet.hidden = !active || !sheetOpen;
    if (sheet.hidden) { sheet.replaceChildren(); return; }
    if (!sheet.firstChild) {
      const { title, cover_url } = getBook();
      const album = el('div', { class: 'bk-tts-album' },
        cover_url ? el('img', { src: cover_url, alt: '' }) : null,
        el('strong', {}, title || ''), chapter, seek, el('small', { class: 'bk-num' }));
      sheet.append(el('div', { class: 'bk-tts-stage' }, album, pane));
    }
    const previous = pane.querySelector('.bk-tts-sheet-body');
    const scroll = sheet.dataset.tab === sheetTab ? previous?.scrollTop : 0;
    sheet.dataset.tab = sheetTab;
    for (const tab of tabs) tab.setAttribute('aria-pressed', String(tab.dataset.tab === sheetTab));
    back.hidden = true;
    chapter.textContent = getHere()?.chapter || '';
    seek.max = sentences.length - 1;
    const body = el('div', { class: 'bk-tts-sheet-body' });
    if (sheetTab === 'options') {
      const chip = (label, selected, action) => el('button', { type: 'button', class: 'bk-chip',
        'aria-pressed': String(selected), onclick: () => { action(); renderSheet(); render(); } }, label);
      if (model !== 'edge-neural') {
        const levels = ['关闭', '克制', '自然', '鲜活'];
        for (const [label, key, value] of [['旁白', 'ttsNarration', narration], ['对白', 'ttsDialogue', dialogue]]) {
          body.append(el('strong', {}, label + '演技'),
            el('div', { class: 'bk-panel-row', role: 'group', 'aria-label': label + '演技' },
              levels.map((name, i) => chip(name, (emotionTags ? value : 0) === i, () => {
                if (!emotionTags) narration = dialogue = 0;
                if (key === 'ttsNarration') narration = i;
                else dialogue = i;
                emotionTags = Boolean(narration || dialogue);
                setPref('ttsVoice', voiceId);
                setPref('ttsEmotionTags', emotionTags);
                setPref('ttsNarration', narration);
                setPref('ttsDialogue', dialogue);
                reloadFromCurrent();
              }))));
        }
      }
      body.append(el('strong', {}, '换人停顿'), el('div', { class: 'bk-panel-row' },
        [0, 120, 240, 400, 600].map(ms => chip(ms + ' ms', pauseMs === ms, () => {
          pauseMs = ms;
          setPref('ttsPauseMs', ms);
        }))));
      body.append(el('strong', {}, '语速'), el('div', { class: 'bk-panel-row' }, RATES.map(r => chip(r + '×', rate === r, () => {
        slowReplay = false; slowTargetIdx = -1;
        audio.playbackRate = rate = r;
        setPref('ttsRate', rate);
        setPref('ttsVoice', voiceId);
      }))), el('strong', {}, '精听'), el('div', { class: 'bk-panel-row' },
        chip('慢听本句', slowReplay, () => jumpTo(sentIdx, true)),
        chip('单句循环', loop, () => { loop = !loop; if (loop && sleepMinutes === -1) sleepMinutes = 0; })),
      el('strong', {}, '定时停止'), el('div', { class: 'bk-panel-row' }, [0, -1, 15, 30, 60].map(n =>
        chip(n === 0 ? '关闭' : n === -1 ? '本章结束' : n + ' 分钟', sleepMinutes === n, () => {
          clearTimeout(sleepTimer);
          sleepMinutes = n;
          if (n === -1) loop = false;
          if (n > 0) sleepTimer = setTimeout(() => {
            sleepMinutes = 0;
            pausePlayback();
            if (sheetOpen) renderSheet();
          }, n * 60000);
        }))));
    } else if (sheetTab === 'script') {
      scriptAway = false;
      const detach = () => { scriptAway = true; back.hidden = false; };
      body.addEventListener('wheel', detach, { passive: true });
      body.addEventListener('touchmove', detach, { passive: true });
      for (let i = 0; i < sentences.length; i += 1) {
        const s = sentences[i];
        const isCur = i === sentIdx;
        const d = Math.abs(i - sentIdx);
        const dist = d === 0 ? '0' : (d === 1 ? '1' : (d === 2 ? '2' : 'far'));
        const row = el('button', {
          type: 'button',
          class: `bk-tts-line${isCur ? ' is-active' : ''}`,
          'data-dist': dist,
          onclick: () => { back.hidden = true; jumpTo(i); },
        },
          el('span', { class: 'bk-tts-spk-tag' }),
          el('span', { class: 'bk-tts-line-txt' }, s.text));
        body.append(row);

      }
    } else if (sheetTab === 'cast') {
      const toggleRow = (label, checked, onchange) => el('label', { class: 'bk-tts-toggle' },
        el('span', {}, label),
        el('input', { type: 'checkbox', checked, onchange: (e) => onchange(e.target.checked) }));
      if (lang === 'ja') {
        const st = prepStatus;
        const isRunning = Boolean(st?.running);
        const weakCnt = Array.isArray(st?.weak_chapters) ? st.weak_chapters.length : 0;
        const isFullReady = Boolean(st && st.chapters_total > 0 && st.chapters_directed >= st.chapters_total && weakCnt === 0);
        const summaryParts = [];
        if (st?.irodori_online) summaryParts.push(st.irodori_steps >= 20 ? `${st.irodori_steps}步满血` : 'Irodori v5');
        if (st?.voices_bound_count) summaryParts.push(`${st.voices_bound_count}位原声`);
        if (st?.chapters_total) {
          const pct = st.avg_rich_ratio ? ` (${Math.round(st.avg_rich_ratio * 100)}%)` : '';
          summaryParts.push(`台本 ${st.chapters_directed || 0}/${st.chapters_total} 章${pct}`);
        }
        if (weakCnt > 0) summaryParts.push(`${weakCnt}章待补标`);
        const detail = isRunning
          ? (st.voices_status === 'extracting' || st.voices_status === 'uploading' || st.voices_status === 'identifying'
            ? (st.voices_detail || '正在提取动画原声…')
            : (st.script_detail || 'Grok 正在精标广播剧台本…'))
          : (st?.error || st?.voices_detail || st?.script_detail || '自动提取番剧原声与 Grok 精细演技台本');
        const actions = el('div', { style: 'display:flex;gap:6px;flex-shrink:0;' });
        if (isRunning) {
          actions.append(el('button', { type: 'button', class: 'bk-cog-chip', disabled: true }, '准备中…'));
        } else if (weakCnt > 0) {
          actions.append(el('button', {
            type: 'button', class: 'bk-cog-chip is-accent',
            onclick: () => void triggerDramaPrep({ forceScript: false, forceVoices: false }),
          }, '补标薄弱章'));
        } else if (isFullReady) {
          actions.append(
            el('button', {
              type: 'button', class: 'bk-cog-chip',
              onclick: () => void triggerDramaPrep({ forceVoices: true, forceScript: false }),
            }, '重提原声'),
            el('button', {
              type: 'button', class: 'bk-cog-chip',
              onclick: () => void triggerDramaPrep({ forceVoices: false, forceScript: true }),
            }, '重标台本'),
          );
        } else {
          actions.append(el('button', {
            type: 'button', class: 'bk-cog-chip is-accent',
            onclick: () => void triggerDramaPrep({ forceScript: false, forceVoices: false }),
          }, '一键满配'));
        }
        body.append(el('div', { class: 'bk-tts-cast-row' },
          el('div', { class: 'bk-tts-cast-meta' },
            el('strong', {}, isFullReady ? '顶配广播剧已就绪' : (isRunning ? '正在后台准备顶配广播剧' : (weakCnt ? '顶配台本有缺口可自动补标' : '顶配广播剧准备'))),
            el('span', {}, [summaryParts.join(' · '), detail].filter(Boolean).join(' — '))),
          actions));
      }
      body.append(
        toggleRow('多角色自动分声线', multiVoice, (v) => {
          multiVoice = v; setPref('ttsMultiVoice', v); reloadFromCurrent(); renderSheet(); if (v) void loadScript(false);
        }),
        el('div', { class: 'bk-tts-cast-row' },
          el('span', {}, '旁白'),
          el('button', { type: 'button', class: 'bk-cog-chip is-accent', onclick: () => { pickingSpeaker = ''; sheetTab = 'voices'; renderSheet(); } }, voiceLabel(voiceId))),
      );
      if (model !== 'edge-neural') {
        const levels = ['关闭', '克制', '自然', '鲜活'];
        const actChip = (label, selected, onclick) => el('button', {
          type: 'button', class: 'bk-chip', 'aria-pressed': String(selected), onclick,
        }, label);
        for (const [label, key, value] of [['旁白感情', 'ttsNarration', narration], ['对白感情', 'ttsDialogue', dialogue]]) {
          body.append(el('div', { class: 'bk-tts-cast-row' },
            el('span', {}, label),
            el('div', { class: 'bk-panel-row', role: 'group', 'aria-label': label },
              levels.map((name, i) => actChip(name, (emotionTags ? value : 0) === i, () => {
                if (!emotionTags) narration = dialogue = 0;
                if (key === 'ttsNarration') narration = i;
                else dialogue = i;
                emotionTags = Boolean(narration || dialogue);
                setPref('ttsVoice', voiceId);
                setPref('ttsEmotionTags', emotionTags);
                setPref('ttsNarration', narration);
                setPref('ttsDialogue', dialogue);
                reloadFromCurrent();
                renderSheet();
                render();
              })))));
        }
      }
      if (multiVoice) {
        if (scriptLoading) body.append(el('p', { class: 'bk-cog-muted' }, '正在分析本章角色…'));
        for (const sp of chapterSpeakers) {
          const curVid = speakerCast[sp.name] || sp.voice_id || '';
          body.append(el('div', { class: 'bk-tts-cast-row' },
            el('div', { class: 'bk-tts-cast-meta' },
              el('strong', {}, sp.name),
              el('span', {}, [sp.line_count ? `${sp.line_count} 句` : '', sp.trait].filter(Boolean).join(' · '))),
            el('button', {
              type: 'button', class: 'bk-cog-chip is-accent',
              onclick: () => { pickingSpeaker = sp.name; sheetTab = 'voices'; renderSheet(); },
            }, voiceLabel(curVid))));
        }
      }
    } else {
      const engines = [['irodori-v5', 'Irodori v5'], ['s3-pro-free', 'Fish S3 Pro'], ['s2.1-pro-free', 'Fish S2.1'], ['edge-neural', '微软极稳']];
      if (pickingSpeaker) body.append(el('div', { class: 'bk-tts-pick-hint' },
          el('span', {}, `为「${pickingSpeaker}」挑选声线`),
          el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => { pickingSpeaker = ''; sheetTab = 'cast'; renderSheet(); } }, '取消')));
      body.append(el('div', { class: 'bk-cog-tabs' }, ...engines.map(([id, name]) => el('button', {
          type: 'button', class: 'bk-cog-tab', 'aria-pressed': String(model === id),
          onclick: () => {
            const engChanged = (id === 'edge-neural') !== (model === 'edge-neural');
            model = id;
            if (id === 'edge-neural' && !voiceId.endsWith('Neural')) {
              voiceId = lang === 'ja' ? 'ja-JP-NanamiNeural' : (lang === 'en' ? 'en-US-AvaMultilingualNeural' : 'zh-CN-XiaoxiaoNeural');
            } else if (id !== 'edge-neural' && (voiceId.endsWith('Neural') || (id !== 'irodori-v5' && isIrodoriVoice(voiceId)))) {
              voiceId = '';
            }
            setPref('ttsModel', model); setPref('ttsVoice', voiceId);
            if (engChanged) { speakerCast = {}; chapterSpeakers = []; }
            reloadFromCurrent();
            if (engChanged && multiVoice) void loadScript(false);
            renderSheet();
          },
        }, name))),
      );
      const pool = (model === 'edge-neural' ? edgeVoices : voices)
        .filter((v) => !v.lang || v.lang === 'auto' || v.lang.startsWith(lang));
      if (model !== 'edge-neural') suggestVoices(body);
      for (const v of pool) body.append(voiceRow(v));
    }
    if (previous) previous.replaceWith(body);
    else pane.append(body);
    if (sheetTab === 'script') updateScriptLabels();
    else if (scroll) body.scrollTop = scroll;
    syncScript();
  }

  function syncScript() {
    if (!sheetOpen) return;
    if (!seek.matches(':active')) {
      seek.value = sentIdx;
      seek.nextSibling.textContent = (sentIdx + 1) + ' / ' + sentences.length + ' 句';
    }
    if (sheetTab !== 'script') return;
    const body = pane.querySelector('.bk-tts-sheet-body');
    const row = body?.children[sentIdx];
    if (!row) return;
    const old = body.querySelector('.is-active');
    if (old && old !== row) {
      old.classList.remove('is-active');
      const label = old.querySelector('.bk-tts-line-txt');
      label.textContent = label.textContent;
      delete label.dataset.count;
    }
    row.classList.add('is-active');
    const rows = body.children;
    for (let i = 0; i < rows.length; i += 1) {
      const d = Math.abs(i - sentIdx);
      rows[i].dataset.dist = d === 0 ? '0' : (d === 1 ? '1' : (d === 2 ? '2' : 'far'));
    }
    tintScript();
    if (!scriptAway) body.scrollTop = row.offsetTop - (body.clientHeight - row.offsetHeight) / 2;
  }

  // Keep transport targets mounted while audio buffers or settings change.
  const open = tab => {
    sheetOpen = !sheetOpen || sheetTab !== tab;
    sheetTab = tab; pickingSpeaker = ''; renderSheet();
  };
  const button = (label, action, text = label, cls = 'bk-btn') => el('button', {
    type: 'button', class: cls, title: label, 'aria-label': label, onclick: action,
  }, text);
  const play = button('继续', togglePause, '▶', 'bk-tts-ico bk-tts-play');
  const speed = button('语速、循环与定时', () => open('options'), '', 'bk-btn bk-tts-speed');
  const script = button('听书台本', () => open('script'), '台本');
  bar.append(script,
    button('上一句', () => jumpTo(sentIdx - 1), '◀', 'bk-tts-ico'), play,
    button('下一句', () => jumpTo(sentIdx + 1), '▶', 'bk-tts-ico'),
    speed, button('角色与声线', () => open('cast'), '声线'),
    button('关闭听书', stop, '×', 'bk-tts-ico'));

  function render() {
    bar.hidden = !active;
    followPill.hidden = !active || !userTurnedAway;
    if (!active) { sheet.hidden = true; sheet.replaceChildren(); return; }
    if (userTurnedAway) {
      followPill.replaceChildren(
        el('button', { type: 'button', class: 'bk-cog-chip is-accent', onclick: () => void startAtChapter({ fromTop: false }) }, '从本页续读'),
        el('button', { type: 'button', class: 'bk-cog-chip', onclick: returnToSpeech }, '回到朗读处'),
      );
    }
    bar.setAttribute('aria-busy', String(buffering));
    script.textContent = buffering ? '合成中' : '台本';
    play.title = playing ? '暂停' : '继续';
    play.setAttribute('aria-label', play.title);
    play.textContent = playing ? 'Ⅱ' : '▶';
    speed.textContent = rate + '×';
    speed.title = [speed.getAttribute('aria-label'), loop && '单句循环', sleepMinutes && '已定时'].filter(Boolean).join(' · ');
    speed.classList.toggle('is-set', loop || Boolean(sleepMinutes));
    syncScript();
  }

  return {
    togglePause,
    isActive: () => active,
    isPlaying: () => active && playing,
    hasLayer: () => sheetOpen,
    hideLayer: () => { if (!sheetOpen) return false; sheetOpen = false; renderSheet(); return true; },
    toggle: () => { if (active) stop(); else { unlockAudioElement(); void startAtChapter({ fromTop: false }); } },
    startFromSelection: ({ pIdx: spIdx, quote }) => { unlockAudioElement(); void startAtChapter({ fromTop: false, matchQuote: quote, matchPIdx: spIdx }); },
    noteManualTurn: () => { if (active && !userTurnedAway) { userTurnedAway = true; render(); } },
    addPronunciation: async (source) => {
      const cleanSrc = String(source || '').trim().slice(0, 40);
      if (!cleanSrc) return;
      const reading = window.prompt(`听书纠音：将「${cleanSrc}」读作（如假名或拼音，仅影响听书不改原文）：`, '');
      if (!reading || !reading.trim()) return;
      const ruleLang = active ? lang : inferLang(bookLanguage, sentences);
      try {
        await api('/api/books/tts/pronunciations', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'add', source: cleanSrc, reading: reading.trim(), scope: 'book', book_id: bookId, lang: ruleLang }),
        });
        toast(`已记住「${cleanSrc}」→「${reading.trim()}」`);
        reloadFromCurrent();
      } catch (err) { toast(err?.message || '纠音没存上', 'error'); }
    },
    dispose: () => { disposed = true; stop(); followPill.remove(); sheet.remove(); bar.remove(); },
  };
}
