// Runs inside the existing opaque sandbox. Only opted-in numeric inputs and switches are shared.
(() => {
  const {id, slug, version} = JSON.parse(document.currentScript.dataset.object);
  const key = 'chat_controls';
  const tag = {id, slug, version};
  const touched = new Set();
  const eligible = ':is(input:is([type=range],[type=checkbox],[type=number]),select:not([multiple]))[id][data-chat-state]';
  const safe = s => /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(s) && !['constructor','prototype'].includes(s);
  const send = msg => (window.webkit?.messageHandlers?.hakoniwaBridge
    ? window.webkit.messageHandlers.hakoniwaBridge.postMessage(msg) : window.parent.postMessage(msg, '*'));
  // Only explicitly numbered choices cross the frame boundary. Never send an option label.
  const choice = option => {
    const raw = option?.getAttribute('value')?.trim();
    return raw && Number.isFinite(Number(raw)) ? Number(raw) : NaN;
  };
  const read = el => el.type === 'select-one' ? choice(el.selectedOptions[0]) :
    el.type === 'checkbox' ? el.checked : el.valueAsNumber;
  const gestures = new WeakMap();
  const sent = new Map();
  // 快捷按钮和配对数字框会同步改写滑块。只对同一次真实事件的捕获和冒泡做差，
  // 不信任脚本自行派发的 input/change，也不把未标记的输入框或默认值带进对话。
  function before(e) {
    if (!e.isTrusted) return;
    const origin = e.target;
    if (e.type === 'click') {
      if (!origin.closest?.('button,[role=button],input[type=button]')) return;
    } else if (!origin.matches?.('input[type=number]') &&
               !(e.type === 'change' && origin.matches?.(eligible))) return;
    const fields = new Map();
    for (const el of document.querySelectorAll(eligible)) {
      if (safe(el.id)) fields.set(el, read(el));
    }
    gestures.set(e, fields);
  }
  function after(e) {
    const fields = gestures.get(e);
    if (!fields) return;
    const controls = {};
    for (const [el, old] of fields) {
      if (!el.isConnected || !el.matches(eligible) || !safe(el.id)) continue;
      const value = read(el);
      if (el !== e.target && Object.is(value, old)) continue;
      if (typeof value !== 'boolean' && (!Number.isFinite(value) || Math.abs(value) > 1e15 || !el.validity.valid)) continue;
      if (sent.get(el.id) === value) continue;
      controls[el.id] = value;
    }
    const entries = Object.entries(controls);
    if (!entries.length || entries.length > 64) return;
    for (const [name, value] of entries) { touched.add(name); sent.set(name, value); }
    send({type:'kv.set', key, value: JSON.stringify({...tag, controls})});
  }
  for (const type of ['click', 'input', 'change']) {
    window.addEventListener(type, before, true);
    window.addEventListener(type, after);
  }
  const requestId = 'restore-controls-' + version;
  window.addEventListener('message', e => {
    const m = e.data;
    if (m?.type !== 'kv.get.result' || m.reqId !== requestId || !m.value) return;
    let saved;
    try { saved = JSON.parse(m.value); } catch { return; }
    if (saved.id !== id || saved.slug !== slug || saved.version > version) return;
    for (const el of document.querySelectorAll(eligible)) {
      const v = saved.controls?.[el.id];
      if (!safe(el.id) || touched.has(el.id) || (el.type==='checkbox' ? typeof v !== 'boolean' : !Number.isFinite(v))) continue;
      if (el.type === 'select-one') {
        const match = Array.from(el.options).find(o => choice(o) === v);
        if (!match) continue;
        el.selectedIndex = match.index;
      } else if (el.type==='checkbox') el.checked=v; else el.value=String(v);
      el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));
    }
  });
  const restore = () => send({type:'kv.get', key, reqId:requestId});
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',restore,{once:true}); else restore();
})();
