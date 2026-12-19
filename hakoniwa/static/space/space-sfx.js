// 箱庭新空间 · 快捷键物理建模音效（space-sfx.js）
// 用户 2026-11-26 试听四套样片后选定「C · 温润圆木（Switch 极简治愈风）」。
// 用 Web Audio 离线预渲染与试听样片完全一致的圆木敲击 AudioBuffer，零网络请求、亚毫秒延迟；
// 正在放歌时自动柔化音量不与歌曲打架，设置 → 快捷键可随时开关。

const STORAGE_KEY = 'hk.space.sfx.v1';
// 按 space-postures.js 的页面顺序排列，从 A3 起的 A 大调五声音阶。
const NOTES = [
  220.0, 246.94, 277.18, 329.63, 369.99,
  440.0, 493.88, 554.37, 659.25, 739.99,
  880.0, 987.77, 1108.73, 1318.51, 1479.98,
];
const BASE_GAIN = 0.251; // 约 -12 dBFS，与用户试听拍板的样片响度一致

let audioCtx = null;
let lastPlayAt = 0;
let warmed = false;
const bufferCache = new Map();

export function isShortcutSfxEnabled() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return saved === null ? true : saved !== '0';
  } catch {
    return true;
  }
}

export function setShortcutSfxEnabled(on) {
  const next = Boolean(on);
  try { localStorage.setItem(STORAGE_KEY, next ? '1' : '0'); } catch { /* ignore */ }
  if (next) playShortcutSfx('open', { force: true });
  return next;
}

function getCtx() {
  if (typeof window === 'undefined') return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!audioCtx) {
    try { audioCtx = new AC({ latencyHint: 'interactive' }); } catch {
      try { audioCtx = new AC(); } catch { return null; }
    }
  }
  if (audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

// 普通浏览器在首次交互时唤醒 AudioContext，预渲染所有切页音与 back / open / tap 的缓冲。
function warmWebAudio() {
  if (warmed || typeof window === 'undefined' || window.__hkShell?.playSfx) return;
  if (!isShortcutSfxEnabled()) return;
  warmed = true;
  const ctx = getCtx();
  if (!ctx) return;
  try {
    for (let i = 0; i < NOTES.length; i += 1) bufferFor(ctx, 'tab', i);
    bufferFor(ctx, 'back', 0);
    bufferFor(ctx, 'open', 0);
    bufferFor(ctx, 'tap', 0);
  } catch { /* ignore */ }
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  const arm = () => {
    warmWebAudio();
    window.removeEventListener('pointerdown', arm, true);
    window.removeEventListener('keydown', arm, true);
  };
  window.addEventListener('pointerdown', arm, { capture: true, passive: true });
  window.addEventListener('keydown', arm, { capture: true, passive: true });
}

function isMusicPlaying() {
  try {
    if (navigator.mediaSession?.playbackState === 'playing') return true;
    const audios = document.querySelectorAll('audio');
    for (const a of audios) {
      if (!a.paused && !a.ended && a.currentTime > 0) return true;
    }
  } catch { /* ignore */ }
  return false;
}

function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function biquadLp(samples, sr, f0, q) {
  const w0 = (2 * Math.PI * f0) / sr;
  const cw = Math.cos(w0);
  const sw = Math.sin(w0);
  const alpha = sw / (2 * q);
  const a0 = 1 + alpha;
  const b0 = ((1 - cw) / 2) / a0;
  const b1 = (1 - cw) / a0;
  const b2 = b0;
  const a1 = (-2 * cw) / a0;
  const a2 = (1 - alpha) / a0;

  const out = new Float32Array(samples.length);
  let x1 = 0; let x2 = 0; let y1 = 0; let y2 = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const x0 = samples[i];
    const y0 = b0 * x0 + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2;
    out[i] = y0;
    x2 = x1; x1 = x0;
    y2 = y1; y1 = y0;
  }
  return out;
}

function renderWoodMono(sr, f0, soft, seed) {
  const dur = 0.14;
  const n = Math.max(1, Math.floor(sr * dur));
  const out = new Float32Array(n);

  // 毡槌轻触瞬态（低通滤波柔化，避免高频刺耳）
  const burstN = Math.max(2, Math.floor(sr * 0.005));
  const rng = mulberry32(seed);
  const rawBurst = new Float32Array(burstN);
  for (let i = 0; i < burstN; i += 1) {
    const env = Math.sin((Math.PI * i) / (burstN - 1)) ** 1.5;
    rawBurst[i] = (rng() * 2 - 1) * env;
  }
  const burst = biquadLp(rawBurst, sr, soft ? 1400 : 1850, 0.85);
  const burstGain = soft ? 0.20 : 0.28;
  for (let i = 0; i < Math.min(n, burst.length); i += 1) {
    out[i] += burst[i] * burstGain;
  }

  // 圆木共鸣模态（基频 + 2x 暖泛音 + 3.92x 马林巴木质泛音）
  const tau1 = soft ? 0.032 : 0.036;
  const twoPi = 2 * Math.PI;
  for (let i = 0; i < n; i += 1) {
    const t = i / sr;
    const att = Math.min(1, t / 0.0018);
    const fDrop = f0 * (1 + 0.03 * Math.exp(-t / 0.004));
    const e1 = att * Math.exp(-t / tau1);
    const e2 = att * Math.exp(-t / 0.009);
    const e3 = att * Math.exp(-t / 0.016);
    out[i] += 0.78 * e1 * Math.sin(twoPi * fDrop * t)
      + 0.18 * e2 * Math.sin(twoPi * (f0 * 3.92) * t)
      + 0.12 * e3 * Math.sin(twoPi * (f0 * 2.0) * t);
  }
  return biquadLp(out, sr, 3600, 0.707);
}

function buildStereoBuffer(ctx, notes) {
  const sr = ctx.sampleRate || 48000;
  let totalDur = 0;
  for (const note of notes) {
    totalDur = Math.max(totalDur, (note.delay || 0) + 0.18);
  }
  const n = Math.max(1, Math.floor(sr * totalDur));
  const left = new Float32Array(n);
  const right = new Float32Array(n);

  for (let idx = 0; idx < notes.length; idx += 1) {
    const { freq, soft = false, gain = 1.0, pan = 0, delay = 0 } = notes[idx];
    const mono = renderWoodMono(sr, freq, soft, 31 + Math.round(freq) + idx * 7);
    const off = Math.floor(delay * sr);
    const gl = gain * Math.sqrt(0.5 * (1 - pan));
    const gr = gain * Math.sqrt(0.5 * (1 + pan));
    const end = Math.min(n, off + mono.length);
    for (let i = Math.max(0, off); i < end; i += 1) {
      const v = mono[i - off];
      left[i] += v * gl;
      right[i] += v * gr;
    }
  }

  // 极轻早期反射空气感（无浑浊尾音）
  const taps = [[0.009, 0.45, 0.30], [0.017, 0.25, 0.42], [0.029, 0.22, 0.18]];
  const rl = new Float32Array(n);
  const rr = new Float32Array(n);
  for (const [dSec, wl, wr] of taps) {
    const d = Math.floor(dSec * sr);
    for (let i = d; i < n; i += 1) {
      rl[i] += left[i - d] * wl;
      rr[i] += right[i - d] * wr;
    }
  }
  const fl = biquadLp(rl, sr, 2800, 0.707);
  const fr = biquadLp(rr, sr, 2800, 0.707);
  let peak = 1e-6;
  for (let i = 0; i < n; i += 1) {
    left[i] += fl[i] * 0.09;
    right[i] += fr[i] * 0.09;
    const m = Math.max(Math.abs(left[i]), Math.abs(right[i]));
    if (m > peak) peak = m;
  }
  const norm = BASE_GAIN / peak;
  const buf = ctx.createBuffer(2, n, sr);
  const chL = buf.getChannelData(0);
  const chR = buf.getChannelData(1);
  for (let i = 0; i < n; i += 1) {
    chL[i] = Math.max(-1, Math.min(1, left[i] * norm));
    chR[i] = Math.max(-1, Math.min(1, right[i] * norm));
  }
  return buf;
}

function bufferFor(ctx, kind, idx) {
  const slot = kind === 'tab' ? Math.min(Math.max(0, Math.trunc(Number(idx) || 0)), NOTES.length - 1) : 0;
  const key = `${ctx.sampleRate}:${kind}:${slot}`;
  if (bufferCache.has(key)) return bufferCache.get(key);
  let notes;
  if (kind === 'back') {
    notes = [
      { freq: 392.0, soft: true, gain: 0.86, pan: 0, delay: 0 },
      { freq: 329.63, soft: true, gain: 0.72, pan: 0, delay: 0.055 },
    ];
  } else if (kind === 'open') {
    notes = [
      { freq: 440.0, soft: false, gain: 0.84, pan: -0.06, delay: 0 },
      { freq: 587.33, soft: false, gain: 0.92, pan: 0.06, delay: 0.048 },
    ];
  } else if (kind === 'tap') {
    notes = [{ freq: 554.37, soft: true, gain: 0.85, pan: 0, delay: 0 }];
  } else {
    const pan = -0.14 + (slot / (NOTES.length - 1)) * 0.28;
    notes = [{ freq: NOTES[slot], soft: false, gain: 0.95, pan, delay: 0 }];
  }
  const buf = buildStereoBuffer(ctx, notes);
  bufferCache.set(key, buf);
  return buf;
}

/**
 * 播放快捷键温润圆木音效。
 * @param {'tab'|'back'|'open'|'tap'} kind
 * @param {{ index?: number, force?: boolean }} [opts]
 */
export function playShortcutSfx(kind = 'tab', opts = {}) {
  if (!opts.force && !isShortcutSfxEnabled()) return false;
  const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (!opts.force && now - lastPlayAt < 24) return false;
  lastPlayAt = now;

  const duck = isMusicPlaying();
  // 在箱庭 Mac 外壳内优先走原生 AVAudioEngine（约 2ms 出声，彻底绕开 WKWebView GPU 进程挂起与切页卡顿）
  if (typeof window !== 'undefined' && typeof window.__hkShell?.playSfx === 'function') {
    try {
      window.__hkShell.playSfx(kind, opts.index ?? 0, duck);
      return true;
    } catch { /* 退回 Web Audio */ }
  }

  const ctx = getCtx();
  if (!ctx) return false;
  try {
    const src = ctx.createBufferSource();
    src.buffer = bufferFor(ctx, kind, opts.index);
    const gainNode = ctx.createGain();
    // 正在放歌时柔化一档，保留触感但不抢音乐
    gainNode.gain.value = duck ? 0.58 : 1.0;
    src.connect(gainNode);
    gainNode.connect(ctx.destination);
    src.start(ctx.currentTime || 0);
    return true;
  } catch {
    return false;
  }
}
