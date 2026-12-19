import { api, el, toast } from '../lib.js';

// Owns only the entry read and its recovery affordance. It never takes a user
// out of a different cinema view to display a late response.
export function createCinemaHomeReader(page, { isActive, isHome, getHome, setHome, renderHome, renderRefresh, focusHome }) {
  let request = 0, reading = false, failed = false;
  const message = el('p', { class:'sp-cin-note', role:'status' });
  const retry = el('button', {
    type:'button', class:'sp-cin-ghost', hidden:true,
    onclick: () => { if (!reading) void load(); },
  }, '重试影视库');
  const state = el('div', { class:'sp-cin-loading' }, message, retry);

  function show() {
    message.textContent = reading ? '正在读影视库…'
      : failed ? '暂时读不到影视库。' : (getHome()?.detail || '还没接上影视库');
    retry.setAttribute('aria-disabled', String(reading));
    if (!reading) retry.hidden = false;
    if (page.firstElementChild !== state) page.replaceChildren(state);
  }

  async function load({ preserve = false } = {}) {
    const mine = ++request;
    reading = true;
    if (isHome() && !getHome()?.connected) show();
    const previous = getHome();
    try {
      const next = await api('/api/cinema', { headers: { 'X-Cinema-Layout': 'wall' } });
      if (mine !== request) return;
      setHome(next);
      failed = false;
    } catch {
      if (mine !== request) return;
      failed = true;
    } finally {
      if (mine === request) reading = false;
    }
    if (!isHome()) return;
    if (failed && getHome()?.connected) {
      if (isActive()) toast('影视库暂时没能刷新，先保留当前内容。', 'error');
      return;
    }
    const restoreFocus = isActive() && document.activeElement === retry && getHome()?.connected;
    if (preserve && previous?.connected && getHome()?.connected) renderRefresh(previous);
    else renderHome();
    if (restoreFocus) focusHome();
  }

  return {
    show,
    load,
    ensure() { if (getHome() || reading || failed) renderHome(); else void load(); },
  };
}
