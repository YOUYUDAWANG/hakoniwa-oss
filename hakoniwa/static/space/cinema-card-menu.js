import { el } from '../lib.js';

export function createCinemaCardMenu() {
  // —— 卡片上的小菜单：放在 body 上（横排会裁掉溢出的部分），Esc、点别处都收起 ——
  let cardMenu = null, cardMenuOrigin = null;
  function closeCardMenu(returnFocus = false) {
    if (!cardMenu) return;
    const origin = cardMenuOrigin;
    cardMenu.remove();
    cardMenu = null;
    cardMenuOrigin = null;
    document.removeEventListener('pointerdown', onMenuOutside, true);
    document.removeEventListener('keydown', onMenuKey, true);
    if (origin?.hasAttribute('aria-expanded')) origin.setAttribute('aria-expanded', 'false');
    if (returnFocus && origin?.isConnected) origin.focus({ preventScroll: true });
  }
  function onMenuOutside(e) { if (cardMenu && !cardMenu.contains(e.target)) closeCardMenu(); }
  function onMenuKey(e) {
    if (!cardMenu) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();     // 只收菜单，不顺带退回上一层
      closeCardMenu(true);
      return;
    }
    if (e.key === 'Tab') {
      closeCardMenu(true);
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Home' || e.key === 'End') {
      const btns = [...cardMenu.querySelectorAll('button[role="menuitem"]:not(:disabled)')];
      if (!btns.length) return;
      e.preventDefault();
      const cur = btns.indexOf(document.activeElement);
      const next = e.key === 'Home' ? 0 : e.key === 'End' ? btns.length - 1
        : e.key === 'ArrowDown' ? (cur + 1) % btns.length : (cur <= 0 ? btns.length - 1 : cur - 1);
      btns[next]?.focus();
    }
  }
  function openCardMenu(x, y, items, origin) {
    closeCardMenu();
    cardMenuOrigin = origin;
    if (origin?.hasAttribute('aria-expanded')) origin.setAttribute('aria-expanded', 'true');
    cardMenu = el('div', { class: 'sp-cin-menu is-pop', role: 'menu' },
      ...items.map(([label, run]) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeCardMenu(true); void run(); } }, label)));
    document.body.append(cardMenu);
    const r = cardMenu.getBoundingClientRect();
    cardMenu.style.left = `${Math.round(Math.min(Math.max(8, x), window.innerWidth - r.width - 8))}px`;
    cardMenu.style.top = `${Math.round(Math.min(Math.max(8, y), window.innerHeight - r.height - 8))}px`;
    setTimeout(() => { if (cardMenu) document.addEventListener('pointerdown', onMenuOutside, true); }, 0);
    document.addEventListener('keydown', onMenuKey, true);
    cardMenu.querySelector('button')?.focus();
  }
  return { openCardMenu, closeCardMenu, cardMenuOpen: () => Boolean(cardMenu) };
}
