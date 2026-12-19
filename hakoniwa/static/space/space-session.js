// 看图 / 放映厅会话：对齐 music-session（心跳取令、回执才算做完）。
// surface: gallery | cinema。每个姿态一个会话 id；切走或销毁后停心跳。

export function connectSpaceSession(surface, controller, post, onChange = () => {}) {
  const id = crypto.randomUUID();
  const key = `hk.space.session.${surface}`;
  sessionStorage.setItem(key, id);
  sessionStorage.setItem('hk.space.session', id); // 对话里附带：当前姿态会话优先
  sessionStorage.setItem('hk.space.surface', surface);

  const readEnabled = () => {
    try {
      const saved = localStorage.getItem('hk.space.control') ?? sessionStorage.getItem('hk.space.control');
      return saved !== 'off';
    } catch { return true; }
  };
  let enabled = readEnabled();
  let busy = false;
  let disposed = false;
  let cinemaPending = false;
  const handled = new Set();
  const receipts = new Map();

  async function tick() {
    if (busy || disposed) return;
    busy = true;
    try {
      for (const [cid, receipt] of receipts) {
        await post(`/api/space/sessions/${id}/commands/${cid}`, receipt);
        receipts.delete(cid);
      }
      if (surface === 'cinema' && disposed) return;
      const response = await post(`/api/space/sessions/${id}`, {
        surface, state: controller.snapshot(), enabled,
      });
      for (const c of response.commands || []) {
        if (surface === 'cinema' && disposed) return; // 旧会话不能驱动重新打开的播放器
        if (handled.has(c.id)) continue;
        handled.add(c.id);
        let result;
        const wasDisabled = !enabled;
        if (!enabled || controller.snapshot().revision !== c.expected_revision) {
          result = { ok: false, reason: 'superseded', state: controller.snapshot() };
        } else {
          result = await controller.command(c.action, c.args || {}, { expectedRevision: c.expected_revision, by: 'nijika' });
        }
        const receipt = {
          status: result.reason === 'superseded' ? 'superseded' : result.ok ? 'applied' : 'failed',
          revision: result.state?.revision,
          reason: result.reason || result.state?.error || '',
        };
        receipts.set(c.id, receipt);
        await post(`/api/space/sessions/${id}/commands/${c.id}`, receipt);
        receipts.delete(c.id);
        if (receipt.status === 'applied') {
          window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
            detail: { surface, action: c.action, state: result.state },
          }));
        } else if (wasDisabled) {
          // 关了动手时别静默吞指令（ref）
          window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
            detail: { surface, action: c.action, blocked: true, state: {} },
          }));
        }
      }
    } catch { /* 断线只让租约过期，不声称执行 */ }
    finally { busy = false; }
  }

  const FAST = 1500; const IDLE = 6000; const HIDDEN = 12000;
  let boostUntil = 0; let timer = null;
  const nextDelay = () => (document.hidden ? HIDDEN : (Date.now() < boostUntil ? FAST : IDLE));
  const loop = async () => {
    await tick();
    if (disposed) return;
    if (cinemaPending) { cinemaPending = false; void loop(); }
    else timer = setTimeout(loop, nextDelay());
  };
  const kick = (ms = 0) => {
    if (disposed) return;
    if (ms > 0) boostUntil = Math.max(boostUntil, Date.now() + ms);
    // 在途时暂停、换集、关闭只需补最新一帧，不能等下一次空闲心跳。
    if (surface === 'cinema' && busy) { cinemaPending = true; return; }
    clearTimeout(timer);
    loop();
  };
  const onRun = (e) => { boostUntil = e.detail?.running ? Infinity : Date.now() + 10000; kick(); };
  const onVisible = () => { if (!document.hidden) kick(); };
  // 操纵未命中刚切到本页：立刻心跳，把短时寄存取走（ref）
  const onMissKick = (e) => {
    if (e?.detail?.surface && e.detail.surface !== surface) return;
    kick(10000);
  };
  window.addEventListener('hk-space-control-miss-kick', onMissKick);
  const onControlPref = (e) => {
    if (typeof e.detail?.enabled === 'boolean') setEnabled(e.detail.enabled);
    else setEnabled(readEnabled());
  };
  function setEnabled(next) {
    enabled = Boolean(next);
    const v = enabled ? 'on' : 'off';
    try { localStorage.setItem('hk.space.control', v); sessionStorage.setItem('hk.space.control', v); } catch { /* */ }
    if (!enabled) controller.invalidate?.();
    kick();
    onChange(enabled);
    return enabled;
  }
  window.addEventListener('hk-agent-run', onRun);
  document.addEventListener('visibilitychange', onVisible);
  window.addEventListener('hk-space-control-change', onControlPref);
  loop();

  return {
    id: () => id,
    surface: () => surface,
    enabled: () => enabled,
    setEnabled,
    toggle() { return setEnabled(!enabled); },
    kick,
    dispose() {
      if (disposed) return;
      disposed = true;
      if (cinemaPending) {
        // conceal 已关闭页面播放器。此刻冻结旧会话的关闭态，不等旧请求回来再读共用播放器。
        const state = controller.snapshot();
        if (!state.playing) {
          void post(`/api/space/sessions/${id}`, { surface, state, enabled: false }).catch(() => {});
        }
      }
      clearTimeout(timer);
      window.removeEventListener('hk-agent-run', onRun);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('hk-space-control-change', onControlPref);
      window.removeEventListener('hk-space-control-miss-kick', onMissKick);
      try {
        if (sessionStorage.getItem(key) === id) sessionStorage.removeItem(key);
        if (sessionStorage.getItem('hk.space.session') === id) {
          sessionStorage.removeItem('hk.space.session');
          sessionStorage.removeItem('hk.space.surface');
        }
      } catch { /* */ }
    },
  };
}
