import {el} from '../lib.js';
import {spIcon} from './space-icons.js';
import {fetchSavedCreations} from './space-api.js';

export function installWorkShelf({anchor, current, openCreation, loadCellar, signal}) {
  // 仅本人选过的页面显示作品入口，沿用大窗里的沙箱。
  const shelfBtn = el('button', {
    type: 'button', class: 'sp-top-pill is-quiet', 'aria-label': '本页收藏的作品',
    onclick: async () => {
      const area = current();
      const mod = await loadCellar();
      if (!mod || signal.aborted || current() !== area || !shelfItems.length) return;
      const list = el('div', {class: 'sp-sanc-list'}, ...shelfItems.map(item => el('button', {
        type: 'button', class: 'sp-sanc-item', onclick: () => { dialog.close(); openCreation(item.slug, {force: true}); },
      }, el('span', {class: 'sp-sanc-item-title'}, item.title))));
      const dialog = mod.mountModalDialog({title: '本页收藏的作品', bodyNode: list});
    },
  }, spIcon('star'), el('span', {}, '作品'));
  let shelfItems = [], shelfVisit = 0;
  async function refreshShelf() {
    const visit = ++shelfVisit, area = current();
    shelfBtn.remove();
    if (!['music','economy','books','calendar'].includes(area)) return;
    try {
      const saved = await fetchSavedCreations();
      if (signal.aborted || visit !== shelfVisit) return;
      shelfItems = saved.filter(c => c.user_heart && c.shelf_area === area);
      if (shelfItems.length) anchor.before(shelfBtn);
    } catch { /* 入口随下次切页或同步重试，不能影响原页面。 */ }
  }
  window.addEventListener('hakoniwa:shelf-change', refreshShelf, {signal});
  window.addEventListener('hakoniwa:resource-changed', e => {
    if (e.detail?.collection === 'sanctuary') void refreshShelf();
  }, {signal});
  void refreshShelf();
  return refreshShelf;
}
