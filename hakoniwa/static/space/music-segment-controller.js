// Opt-in playback range for one loaded track. Never persisted.
export function createSegmentController({
  audio, revision, duration, onChange = () => {},
  frame = globalThis.requestAnimationFrame?.bind(globalThis),
  cancelFrame = globalThis.cancelAnimationFrame?.bind(globalThis),
}) {
  const MIN_SPAN = .5, END_MARGIN = .35;
  let state = null, ownSeek = false, frameId = null;
  const listeners = [];
  const listen = (name, fn) => { listeners.push([name, fn]); audio.addEventListener(name, fn); };

  function stopFrames() {
    if (frameId !== null) cancelFrame?.(frameId);
    frameId = null;
  }
  function clear() {
    if (!state) return;
    state = null; ownSeek = false; stopFrames(); onChange(null);
  }
  function valid() { if (state && state.revision !== revision()) clear(); return Boolean(state); }
  function tick() {
    if (!valid() || state.b === null || audio.paused || audio.seeking || ownSeek || audio.currentTime < state.b) return;
    ownSeek = true;
    try {
      audio.currentTime = state.a;
    } catch {
      clear();
    } finally {
      // 若浏览器未同步触发 seeked（如音频状态切换或测试桩），在同步跳转栈结束后恢复，避免永久锁死段落循环
      if (!audio.seeking) ownSeek = false;
    }
  }
  function nextFrame() {
    frameId = null;
    tick();
    keepFrames();
  }
  function keepFrames() {
    if (!frame || frameId !== null || !valid() || state.b === null || audio.paused) return;
    frameId = frame(nextFrame);
  }
  listen('timeupdate', tick);
  listen('playing', keepFrames);
  listen('pause', stopFrames);
  listen('emptied', clear);
  listen('ended', clear);
  listen('error', clear);
  listen('seeking', () => {
    if (valid() && state.b !== null && !ownSeek && (audio.currentTime < state.a || audio.currentTime >= state.b)) clear();
  });
  listen('seeked', () => { ownSeek = false; });

  const snapshot = () => valid() ? { a: state.a, b: state.b } : null;
  return {
    get state() { return snapshot(); },
    markA() {
      if (!revision() || !Number.isFinite(audio.currentTime) || audio.readyState < 1) return false;
      state = { a: audio.currentTime, b: null, revision: revision() };
      ownSeek = false; stopFrames(); onChange(snapshot()); return true;
    },
    markB() {
      if (!valid()) return false;
      const b = audio.currentTime, end = duration();
      if (b - state.a < MIN_SPAN || !Number.isFinite(b) || !Number.isFinite(end) || b > end - END_MARGIN) return false;
      state.b = b;
      onChange(snapshot());
      keepFrames();
      return true;
    },
    clear,
    dispose() { clear(); listeners.forEach(([event, handler]) => audio.removeEventListener(event, handler)); },
  };
}
