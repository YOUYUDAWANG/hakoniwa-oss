import { el } from '../lib.js';

const isTransient = (error) => error?.status === 0 || error?.status === 429 || error?.status >= 500;

// The optional day page can fail independently. An explicit denial must win
// over a concurrent transient error, so retaining does not bring it back.
export async function readReviewDay(daily, page) {
  const optional = page.then(value => ({ value }), error => ({ error }));
  try { return [await daily, (await optional).value || null]; }
  catch (error) {
    if (isTransient(error)) {
      const secondary = (await optional).error;
      if (secondary?.status === 401 || secondary?.status === 403) throw secondary;
    }
    throw error;
  }
}

// Keep a same-day record readable on temporary failures, never after a denial
// or beneath a header that names another day.
export function createReviewDayReadFeedback(inner) {
  let retry = null;
  const message = el('span', { role: 'status' });
  const button = el('button', { type: 'button', class: 'sp-rev-act-btn is-compact is-applied', onclick: () => {
    if (!retry || button.getAttribute('aria-disabled') === 'true') return;
    button.setAttribute('aria-disabled', 'true');
    retry();
  } }, '重试同步当日');
  const root = el('div', { class: 'sp-rev-day-read-feedback', hidden: true }, message, button);

  function clear() {
    if (document.activeElement === button) root.closest('[role="tabpanel"]')?.focus({ preventScroll: true });
    root.hidden = true;
    message.textContent = '';
    button.removeAttribute('aria-disabled');
    retry = null;
  }

  return {
    root, clear,
    prepare(requested, displayed, destroyMap) {
      if (requested === displayed && inner.firstElementChild) return false;
      clear();
      destroyMap();
      inner.replaceChildren(el('p', { class: 'sp-rev-empty-hint', role: 'status' }, '正在读取所选日期…'));
      return true;
    },
    retain({ background, requested, displayed, error, onRetry }) {
      if (!background || !requested || requested !== displayed || !inner.firstElementChild || !isTransient(error)) return false;
      retry = onRetry;
      button.removeAttribute('aria-disabled');
      root.hidden = false;
      message.textContent = '暂时无法同步，仍显示上次读到的当日记录。';
      return true;
    },
  };
}
