// ★ NijikaOS Web Audio Tactile SFX & 4-Channel Ambient Soundscape Engine
// 对标 Poolsuite FM + Teenage Engineering 器物级微交互声效与真实可听的 Lo-Fi / 白噪音混音台

let audioCtx = null;

function getCtx() {
  if (typeof window === 'undefined') return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!audioCtx) {
    try { audioCtx = new AC(); } catch { return null; }
  }
  if (audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

let sfxEnabled = true;
try {
  const saved = localStorage.getItem('nijika-os-sfx');
  if (saved !== null) sfxEnabled = saved !== '0';
} catch { /* ignore */ }

// 空闲时先把 AudioContext 建好（暂停状态，不出声）：Chrome 第一次 new AudioContext 要初始化音频设备，
// 同步卡主线程约 250ms；原来等第一次点击才建，正好卡在打开窗口的动画上（2026-11-09 实测点 Dock「对话」卡 284ms）。
// 之后第一次出声只需 resume()，是异步的。
export function warmAudio() {
  if (!sfxEnabled || audioCtx || typeof window === 'undefined') return;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  try { audioCtx = new AC(); } catch { /* 没有声卡等：第一次出声时再试 */ }
}
if (typeof window !== 'undefined') {
  const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 1200));
  idle(() => warmAudio(), { timeout: 4000 });
}

export function isSfxEnabled() {
  return sfxEnabled;
}

export function setSfxEnabled(on) {
  sfxEnabled = Boolean(on);
  try { localStorage.setItem('nijika-os-sfx', sfxEnabled ? '1' : '0'); } catch { /* ignore */ }
  if (sfxEnabled) sfx.click();
}

function playTone({ freq = 440, freqEnd = null, type = 'sine', dur = 0.08, gain = 0.045, delay = 0 }) {
  if (!sfxEnabled) return;
  const ctx = getCtx();
  if (!ctx) return;
  try {
    const t0 = ctx.currentTime + delay;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t0);
    if (freqEnd) {
      osc.frequency.exponentialRampToValueAtTime(Math.max(20, freqEnd), t0 + dur);
    }
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.linearRampToValueAtTime(gain, t0 + Math.min(0.012, dur * 0.25));
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(g);
    g.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.01);
  } catch { /* ignore */ }
}

export const sfx = {
  click() {
    playTone({ freq: 680, freqEnd: 320, type: 'triangle', dur: 0.032, gain: 0.03 });
  },
  open() {
    playTone({ freq: 523.25, freqEnd: 659.25, type: 'sine', dur: 0.09, gain: 0.038, delay: 0 });
    playTone({ freq: 783.99, freqEnd: 1046.5, type: 'sine', dur: 0.12, gain: 0.032, delay: 0.045 });
  },
  minimize() {
    playTone({ freq: 587.33, freqEnd: 293.66, type: 'sine', dur: 0.12, gain: 0.035 });
  },
  snap() {
    playTone({ freq: 240, freqEnd: 140, type: 'triangle', dur: 0.055, gain: 0.05 });
    playTone({ freq: 880, freqEnd: 880, type: 'sine', dur: 0.07, gain: 0.025, delay: 0.025 });
  },
  done() {
    // Major 7th cheerful chord arpeggio (F4 - A4 - C5 - E5)
    const notes = [349.23, 440.0, 523.25, 659.25];
    notes.forEach((f, i) => {
      playTone({ freq: f, type: 'triangle', dur: 0.18, gain: 0.04, delay: i * 0.055 });
    });
  },
  sticker() {
    playTone({ freq: 420, freqEnd: 840, type: 'sine', dur: 0.065, gain: 0.04 });
  },
  menu() {
    playTone({ freq: 540, freqEnd: 720, type: 'sine', dur: 0.045, gain: 0.028 });
  },
};

// ============================================================================
// 4-Channel Real-Time Ambient Soundscape & Lo-Fi Synthesizer
// ============================================================================
const CHANNELS = {
  lofi: { id: 'lofi', name: '暖调 Lo-Fi 电台', icon: '🎵', active: false, volume: 0.45, nodes: null },
  rain: { id: 'rain', name: '窗外淅沥雨声', icon: '🌧️', active: false, volume: 0.4, nodes: null },
  cafe: { id: 'cafe', name: '午后咖啡书房', icon: '☕', active: false, volume: 0.35, nodes: null },
  fire: { id: 'fire', name: '深夜壁炉暖火', icon: '🔥', active: false, volume: 0.4, nodes: null },
};

function createNoiseBuffer(ctx, seconds = 3, mode = 'pink') {
  const rate = ctx.sampleRate;
  const len = rate * seconds;
  const buf = ctx.createBuffer(1, len, rate);
  const data = buf.getChannelData(0);
  let b0 = 0, b1 = 0, b2 = 0, b3 = 0, b4 = 0, b5 = 0, b6 = 0;
  for (let i = 0; i < len; i++) {
    const white = Math.random() * 2 - 1;
    if (mode === 'brown') {
      b0 = (b0 + 0.02 * white) / 1.02;
      data[i] = b0 * 3.2;
    } else {
      b0 = 0.99886 * b0 + white * 0.0555179;
      b1 = 0.99332 * b1 + white * 0.0750759;
      b2 = 0.96900 * b2 + white * 0.1538520;
      b3 = 0.86650 * b3 + white * 0.3104856;
      b4 = 0.55000 * b4 + white * 0.5329522;
      b5 = -0.7616 * b5 - white * 0.0168980;
      data[i] = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.04;
      b6 = white * 0.115926;
    }
  }
  return buf;
}

function startChannelNodes(chId) {
  const ctx = getCtx();
  if (!ctx) return null;
  const ch = CHANNELS[chId];
  const master = ctx.createGain();
  master.gain.value = ch.volume * 0.22;
  master.connect(ctx.destination);

  if (chId === 'rain' || chId === 'cafe' || chId === 'fire') {
    const src = ctx.createBufferSource();
    src.buffer = createNoiseBuffer(ctx, 4, chId === 'fire' ? 'brown' : 'pink');
    src.loop = true;
    const filter = ctx.createBiquadFilter();
    if (chId === 'rain') {
      filter.type = 'bandpass';
      filter.frequency.value = 1100;
      filter.Q.value = 0.7;
    } else if (chId === 'cafe') {
      filter.type = 'lowpass';
      filter.frequency.value = 520;
    } else {
      filter.type = 'lowpass';
      filter.frequency.value = 280;
    }
    src.connect(filter);
    filter.connect(master);
    src.start();
    return {
      master,
      stop() {
        try { src.stop(); src.disconnect(); master.disconnect(); } catch { /* ignore */ }
      },
    };
  }

  if (chId === 'lofi') {
    // Warm Lo-Fi Rhodes chord progression loop (Fmaj7 -> Em7 -> Dm7 -> Cmaj7)
    const chords = [
      [174.61, 220.0, 261.63, 329.63],
      [164.81, 196.0, 246.94, 293.66],
      [146.83, 174.61, 220.0, 261.63],
      [130.81, 164.81, 196.0, 246.94],
    ];
    let step = 0;
    const playChord = () => {
      if (!ch.active) return;
      const notes = chords[step % chords.length];
      step += 1;
      const now = ctx.currentTime;
      for (const freq of notes) {
        const osc = ctx.createOscillator();
        const g = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(freq, now);
        g.gain.setValueAtTime(0.0001, now);
        g.gain.linearRampToValueAtTime(0.09, now + 0.18);
        g.gain.exponentialRampToValueAtTime(0.001, now + 2.3);
        osc.connect(g);
        g.connect(master);
        osc.start(now);
        osc.stop(now + 2.35);
      }
    };
    playChord();
    const timer = setInterval(playChord, 2400);
    return {
      master,
      stop() {
        clearInterval(timer);
        try { master.disconnect(); } catch { /* ignore */ }
      },
    };
  }
  return null;
}

export const ambientMixer = {
  getChannels() {
    return Object.values(CHANNELS);
  },
  isAnyPlaying() {
    return Object.values(CHANNELS).some((c) => c.active);
  },
  getLevel(chId) {
    const ch = CHANNELS[chId];
    return ch && ch.active ? (ch.volume || 0) : 0;
  },
  setChannel(chId, vol) {
    const ch = CHANNELS[chId];
    if (!ch) return;
    const v = Math.max(0, Math.min(1, Number(vol) || 0));
    ch.volume = v;
    if (v > 0.01) {
      if (!ch.active) {
        ch.active = true;
        ch.nodes = startChannelNodes(chId);
      }
      if (ch.nodes?.master) {
        ch.nodes.master.gain.value = v * 0.22;
      }
    } else if (ch.active) {
      ch.active = false;
      if (ch.nodes) { ch.nodes.stop(); ch.nodes = null; }
    }
    window.dispatchEvent(new CustomEvent('nijika-os-audio-change'));
  },
  toggle(chId, force = null) {
    const ch = CHANNELS[chId];
    if (!ch) return false;
    const next = force !== null ? Boolean(force) : !ch.active;
    if (next && !ch.active) {
      ch.active = true;
      ch.nodes = startChannelNodes(chId);
    } else if (!next && ch.active) {
      ch.active = false;
      if (ch.nodes) { ch.nodes.stop(); ch.nodes = null; }
    }
    window.dispatchEvent(new CustomEvent('nijika-os-audio-change'));
    return ch.active;
  },
  setVolume(chId, vol) {
    const ch = CHANNELS[chId];
    if (!ch) return;
    ch.volume = Math.max(0, Math.min(1, Number(vol) || 0));
    if (ch.nodes?.master) {
      ch.nodes.master.gain.value = ch.volume * 0.22;
    }
    window.dispatchEvent(new CustomEvent('nijika-os-audio-change'));
  },
  stopAll() {
    for (const id of Object.keys(CHANNELS)) {
      this.toggle(id, false);
    }
  },
};
