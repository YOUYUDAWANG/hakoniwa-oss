// Explicit current-tab delegation. Reload creates a new lease, never replays old commands.
export function connectMusicSession(engine, post, open, onChange = () => {}) {
  const id = crypto.randomUUID();
  sessionStorage.setItem('hk.music.session', id);
  const readEnabled = () => {
    try {
      const saved = localStorage.getItem('hk.music.control') ?? sessionStorage.getItem('hk.music.control');
      return saved !== 'off';
    } catch { return true; }
  };
  let enabled = readEnabled();
  let busy = false;
  let disposed = false;
  let authPaused = false;
  const handled = new Set();
  const receipts = new Map();

  const readMeta = () => {
    if (engine.meta) return engine.meta();
    const { queue: _q, ...rest } = engine.snapshot();
    return rest;
  };
  let lastKickSig = '';

  async function tick() {
    if (busy || disposed) return;
    busy = true;
    try {
      for (const [cid, receipt] of receipts) {
        await post(`/api/music/sessions/${id}/commands/${cid}`, receipt);
        receipts.delete(cid);
      }
      // 服务端只看正在放的这首和播放状态：整条队列不带（队列不设上限，几千首每次都传会撑爆这一下）
      const state = readMeta();
      const response = await post(`/api/music/sessions/${id}`, { state, enabled });
      authPaused = false;
      for (const c of response.commands || []) {
        if (handled.has(c.id)) continue;
        handled.add(c.id);
        if (handled.size > 200) handled.delete(handled.values().next().value);
        let result;
        // append_picks 只改「接下来」，不换正在放的歌。暂停、拖进度会把版本号加一，不因此丢掉刚挑的下一首。
        const queueOnly = c.action === 'append_picks';
        const wasDisabled = !enabled;
        if (!enabled || (!queueOnly && readMeta().revision !== c.expected_revision)) {
          result = { ok: false, reason: 'superseded', state: readMeta() };
        } else if (c.action === 'open') {
          open();
          result = { ok: true, state: readMeta() };
        } else {
          result = await engine.command(c.action, c.args, queueOnly ? { by: 'nijika' } : { expectedRevision: c.expected_revision, by: 'nijika' });
        }
        const receipt = {
          status: result.reason === 'superseded' ? 'superseded' : result.ok ? 'applied' : 'failed',
          playback_status: result.state.status,
          revision: result.state.revision,
          reason: result.reason || result.state.error,
        };
        receipts.set(c.id, receipt);
        await post(`/api/music/sessions/${id}/commands/${c.id}`, receipt);
        receipts.delete(c.id);
        // 与看图/放映厅对齐：操纵落成后通知壳层粘住「她在听歌…」（整体性 ref / ref）
        if (receipt.status === 'applied') {
          const song = result.state?.song || engine.current?.() || {};
          window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
            detail: {
              surface: 'music',
              action: c.action,
              state: { title: song.title || song.name || '', name: song.title || song.name || '' },
            },
          }));
        } else if (wasDisabled) {
          // 关了动手时别静默吞指令（ref）
          window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
            detail: { surface: 'music', action: c.action, blocked: true, state: {} },
          }));
        }
      }
    } catch (err) {
      if (err?.status === 401 || err?.status === 403) authPaused = true;
      /* lease expires when disconnected; never claim execution */
    }
    finally { busy = false; }
  }

  // 心跳频率按需（2026-11-09：原来不管有没有在用，每 1.5 秒一次、每次写库，后台标签页也不停）。
  // 管家正在跑一轮（可能要控制音乐）及之后 10 秒：1.5 秒，点歌仍是秒级；平时 6 秒；标签页在后台 12 秒。都短于服务端 15 秒的在线判定。
  const FAST = 1500;
  const IDLE = 6000;
  const HIDDEN = 12000;
  let boostUntil = 0;
  let timer = null;
  const nextDelay = () => (document.hidden ? HIDDEN : (Date.now() < boostUntil ? FAST : IDLE));
  const loop = async () => { await tick(); if (!disposed && !authPaused) timer = setTimeout(loop, nextDelay()); };
  const kick = (ms = 0) => {
    if (disposed) return;
    authPaused = false;
    if (ms > 0) boostUntil = Math.max(boostUntil, Date.now() + ms);
    clearTimeout(timer);
    loop();
  };
  const onRun = (e) => { boostUntil = e.detail?.running ? Infinity : Date.now() + 10000; kick(); };
  let handoffTimer = null;
  let lastHandoffKey = '';
  let hasPlayedInTab = false;
  const buildHandoffPayload = () => {
    const snap = engine.snapshot();
    if (!snap || !snap.song || !snap.song.id) return null;
    const queue = Array.isArray(snap.queue) ? snap.queue : [];
    const queueIndex = Number.isInteger(snap.index) && snap.index >= 0 && snap.index < queue.length ? snap.index : 0;
    return {
      device: 'web',
      song: snap.song,
      queue,
      queue_index: queueIndex,
      position: Number(snap.position) || 0,
      duration: Number(snap.duration) || 0,
      status: snap.status === 'playing' ? 'playing' : 'paused',
      repeat: snap.repeat || 'off',
    };
  };
  const sendHandoff = (keepalive = false) => {
    if (disposed || !hasPlayedInTab) return;
    clearTimeout(handoffTimer);
    handoffTimer = null;
    const payload = buildHandoffPayload();
    if (!payload) return;
    const meta = readMeta();
    lastHandoffKey = `${payload.song.id}|${payload.status}|${payload.repeat}|${payload.queue.length}|${meta.queueVersion ?? ''}`;
    if (keepalive && typeof fetch === 'function') {
      const body = JSON.stringify(payload);
      // 浏览器规范限制 keepalive 请求体 <= 64KB；超限时退回常规异步 fetch，确保完整长队列不因 keepalive 抛错丢失
      fetch('/api/music/handoff', {
        method: 'POST',
        credentials: 'same-origin',
        keepalive: body.length <= 60000,
        headers: { 'Content-Type': 'application/json' },
        body,
      }).catch(() => {});
      return;
    }
    Promise.resolve(post('/api/music/handoff', payload)).catch(() => {});
  };
  const scheduleHandoff = () => {
    if (disposed) return;
    const snap = readMeta();
    if (!snap || !snap.song || !snap.song.id) return;
    if (snap.status === 'playing') hasPlayedInTab = true;
    if (!hasPlayedInTab) return;
    const st = snap.status === 'playing' ? 'playing' : (snap.status === 'paused' ? 'paused' : '');
    if (!st) return;
    const qLen = snap.queueLength ?? (Array.isArray(snap.queue) ? snap.queue.length : 0);
    const nextKey = `${snap.song.id}|${st}|${snap.repeat || 'off'}|${qLen}|${snap.queueVersion ?? ''}`;
    if (nextKey === lastHandoffKey) return;
    clearTimeout(handoffTimer);
    handoffTimer = setTimeout(() => sendHandoff(false), 2500);
  };
  const onPageHide = () => sendHandoff(true);
  const onVisible = () => { if (!document.hidden) kick(); else sendHandoff(true); };
  // 操纵未命中刚打开听歌：立刻心跳一次，好把短时寄存的指令取走（ref）
  const onMissKick = () => kick(10000);
  window.addEventListener('hk-space-control-miss-kick', onMissKick);
  // 仅在换歌、播/停切换或队列版本/长度变更时立刻心跳（调音量、seek、循环模式不击穿节拍）（ref）
  const onMusicChange = () => {
    const s = readMeta();
    const qLen = s?.queueLength ?? (Array.isArray(s?.queue) ? s.queue.length : 0);
    const sig = `${s?.song?.id || ''}|${s?.status || ''}|${s?.queueVersion ?? ''}|${qLen}`;
    if (sig !== lastKickSig) {
      lastKickSig = sig;
      kick(8000);
    }
    scheduleHandoff();
  };
  window.addEventListener('nijika-music-change', onMusicChange);
  window.addEventListener('pagehide', onPageHide);

  // 默认只动听歌键：听歌页「聊天里点歌」不该顺手关看图/放映厅（ref）。
  // 设置「页面里让她动手」会自己写两把键并派事件，这里 syncSpace 仅给显式联调用。
  function setEnabled(next, { syncSpace = false } = {}) {
    enabled = Boolean(next);
    const v = enabled ? 'on' : 'off';
    try {
      localStorage.setItem('hk.music.control', v);
      sessionStorage.setItem('hk.music.control', v);
      if (syncSpace) {
        localStorage.setItem('hk.space.control', v);
        sessionStorage.setItem('hk.space.control', v);
      }
    } catch { /* */ }
    if (!enabled) engine.invalidate();
    kick();
    onChange(enabled);
    if (syncSpace) {
      window.dispatchEvent(new CustomEvent('hk-space-control-change', { detail: { enabled } }));
    }
    return enabled;
  }

  // 设置「页面里让她动手」与看图会话同一把开关（ref）
  const onControlPref = (e) => {
    if (typeof e.detail?.enabled === 'boolean') setEnabled(e.detail.enabled, { syncSpace: false });
    else setEnabled(readEnabled(), { syncSpace: false });
  };

  window.addEventListener('hk-agent-run', onRun);
  document.addEventListener('visibilitychange', onVisible);
  window.addEventListener('hk-space-control-change', onControlPref);
  window.addEventListener('hk-music-control-change', onControlPref);
  loop();

  return {
    enabled: () => enabled,
    setEnabled,
    toggle() { return setEnabled(!enabled); },
    kick,
    dispose() {
      disposed = true;
      clearTimeout(timer);
      clearTimeout(handoffTimer);
      window.removeEventListener('hk-agent-run', onRun);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('hk-space-control-change', onControlPref);
      window.removeEventListener('hk-music-control-change', onControlPref);
      window.removeEventListener('hk-space-control-miss-kick', onMissKick);
      window.removeEventListener('nijika-music-change', onMusicChange);
      window.removeEventListener('pagehide', onPageHide);
    },
  };
}
