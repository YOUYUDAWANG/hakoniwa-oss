import { el } from '../lib.js';

/** 阅读设置：同一套选项既放在设置面板里，也能在阅读器里就地调（JHenTai 的阅读菜单） */
export function galleryReaderOptions(prefs, setPref) {
  const pick = (title, key, choices) => el('div', { class: 'sp-gal-sheet-row' }, el('span', {}, title), el('div', { class: 'sp-gal-sheet-chips' },
    ...choices.map(([v, label]) => el('button', {
      type: 'button', class: `sp-chip-btn${String(prefs[key]) === v ? ' is-active' : ''}`,
      'data-reader-key': key, 'data-reader-choice': v, 'aria-pressed': String(String(prefs[key]) === v),
      onclick: (ev) => { ev.stopPropagation(); void setPref({ [key]: v }, { reload: false }); },
    }, label))));
  const flip = (label, key, note = '') => {
    const on = prefs[key] !== false && Boolean(prefs[key] ?? true);
    return el('button', {
      type: 'button', role: 'switch', 'aria-checked': String(on), class: `sp-gal-switch${on ? ' is-on' : ''}`,
      'data-reader-key': key,
      onclick: (ev) => { ev.stopPropagation(); void setPref({ [key]: !Boolean(prefs[key]) }, { reload: false }); },
    }, el('span', { class: 'sp-gal-switch-label' }, label, note ? el('small', {}, note) : null), el('span', { class: 'sp-gal-switch-knob', 'aria-hidden': 'true' }));
  };
  return [
    pick('阅读方式', 'reader_mode', [['scroll', '上下连续'], ['hlist', '左右连续'], ['ltr', '单页 左→右'], ['rtl', '单页 右→左'], ['double', '双页'], ['double_rtl', '双页 右→左']]),
    pick('上下连续时', 'reader_fit', [['width', '适应宽度'], ['height', '一页一屏']]),
    pick('页间距', 'reader_gap', [['none', '无'], ['small', '小'], ['large', '大']]),
    pick('阅读区宽度', 'reader_width', [['100', '100%'], ['80', '80%'], ['60', '60%']]),
    pick('自动翻页间隔', 'reader_auto', [['2', '2 秒'], ['3', '3 秒'], ['5', '5 秒'], ['8', '8 秒']]),
    flip('底部缩略图条', 'reader_thumbs'),
    flip('双页时封面单独一页', 'reader_first_alone'),
    flip('读完自动接下一件', 'reader_next', '自动翻页读到最后一页时'),
  ];
}

export function syncGalleryReaderOptions(readerSet, prefs) {
  // 保存回执不换按钮节点，键盘可继续改下一项。
  for (const control of readerSet.querySelectorAll('[data-reader-key]')) {
    const value = prefs[control.dataset.readerKey];
    const choice = control.dataset.readerChoice;
    if (choice === undefined) {
      control.classList.toggle('is-on', Boolean(value));
      control.setAttribute('aria-checked', String(Boolean(value)));
    } else {
      const selected = String(value) === choice;
      control.classList.toggle('is-active', selected);
      control.setAttribute('aria-pressed', String(selected));
    }
  }
}

export function galleryReaderPageAtLine(images, line, horiz) {
  // 连续模式的页首沿滚动轴有序。仍取基准线之前最后一页，不逐页读取布局。
  let low = 0, high = images.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    const r = images[mid].getBoundingClientRect();
    if ((horiz ? r.left : r.top) <= line) low = mid + 1;
    else high = mid;
  }
  return Math.max(0, low - 1);
}

/** 连续模式显式选页后记下目标轴向与落点（含触底钳位或回到首页零位移），防尚未派发的旧 scroll 把页码弹回。 */
export function makeReaderScrollHold(horiz, pos) {
  return { horiz: Boolean(horiz), pos: Number(pos) || 0 };
}

export function matchesReaderScrollHold(hold, horiz, pos) {
  return Boolean(hold && hold.horiz === Boolean(horiz) && Math.abs((Number(pos) || 0) - hold.pos) <= 2);
}

/** 连续模式显式选页与滚动追踪协同器：统一处理旧 rAF 取消、落点保护及用户主动滚动恢复。 */
export function createGalleryReaderScrollGuard({
  track, getMode, isActive, getImages, getPage, ensurePage, onSyncPage,
  raf = requestAnimationFrame, cancelRaf = cancelAnimationFrame,
}) {
  let rafId = 0, hold = null;
  const reset = () => { if (rafId) { cancelRaf(rafId); rafId = 0; } hold = null; };
  const jumpTo = (page, { scroll = true } = {}) => {
    if (!scroll) return;
    reset();
    const mode = getMode(), horiz = mode === 'hlist', prop = horiz ? 'scrollLeft' : 'scrollTop';
    const im = getImages()[page];
    if (im && (page > 0 || track.scrollLeft || track.scrollTop)) {
      ensurePage(page);
      const a = im.getBoundingClientRect(), b = track.getBoundingClientRect();
      track[prop] += horiz ? (a.left - b.left) : (a.top - b.top);
    }
    hold = makeReaderScrollHold(horiz, track[prop]);
  };
  const onScroll = () => {
    const mode = getMode();
    if (rafId || !isActive() || (mode !== 'scroll' && mode !== 'hlist')) return;
    rafId = raf(() => {
      rafId = 0;
      const curMode = getMode(), imgs = getImages();
      if (!isActive() || (curMode !== 'scroll' && curMode !== 'hlist') || !imgs.length) return;
      const horiz = curMode === 'hlist', h = hold;
      hold = null;
      if (matchesReaderScrollHold(h, horiz, horiz ? track.scrollLeft : track.scrollTop)) return;
      const box = track.getBoundingClientRect();
      const line = horiz ? box.left + box.width * 0.4 : box.top + box.height * 0.4;
      const cur = galleryReaderPageAtLine(imgs, line, horiz);
      if (cur !== getPage()) onSyncPage(cur);
    });
  };
  return { jumpTo, onScroll, reset };
}
