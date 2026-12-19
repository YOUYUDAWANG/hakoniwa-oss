// 单曲曲绘「轻量速览」（music-art-lightbox.js）
// 2026-11-28 减法重做（用户实测反馈「点击中间 4/4 跳出来的画廊有两重，而且这两重都太重了」）：
// 1. 彻底砍掉「外层 3 列黑底管理网格 + 内层 94% 黑底大图层」的双重套娃，合并为唯一一层 macOS Quick Look 式轻透速览；
// 2. 去掉死黑遮罩、顶栏、底栏文字按钮堆与快捷键说明书：半透轻雾背景透出舞台余韵，中央无框原图，底部仅留一颗通透微缩胶片条 + 4 枚线条小图标，点空白或按一次 Esc 立即收起。

import { el, toast, confirmDialog } from '../lib.js';
import { extraFeedback } from './music-art-forms.js';
import { spIcon } from './space-icons.js';
import { captureFocusReturn, getTabbableElements } from './overlay-primitives.js';
import {
  loadSongArtImages, selectSongArt, setSongArtCover, archiveSongArtImage, deleteSongArtImage, repairSongArtImage,
  saveSongArtTasteTags, POSITIVE_TASTE_TAGS, NEGATIVE_TASTE_TAGS, DEFECT_QUICK_TAGS,
  REPAIR_QUICK_CHIPS, songArtMeta, subscribeSongArtState,
} from './music-song-art.js';

let activeCloser = null;
let activeViewerCloser = null;

export function closeSongArtLightbox() {
  activeCloser?.();
}

export function closeSharedArtViewer() {
  activeViewerCloser?.();
}

export function songArtLightboxOpen() {
  return Boolean(activeCloser);
}

function isTopArtModal(overlay) {
  if (document.querySelector('dialog[open]')) return false;
  const modals = document.querySelectorAll('.spm-lb:not(.is-leaving)');
  return modals.length > 0 && modals[modals.length - 1] === overlay;
}

// 保持轻量速览的原有层级和快捷键，只管理最上层速览的键盘焦点。
function artModalFocus(overlay) {
  const restore = captureFocusReturn();
  const focus = (target = overlay) => target.focus({ preventScroll: true });
  return {
    focus: () => focus(),
    restore: () => {
      restore({ closedContainer: overlay });
      overlay.inert = true;
    },
    replace(host, ...children) {
      const previous = document.activeElement;
      const wasInside = host.contains(previous);
      const label = previous?.getAttribute?.('aria-label');
      const tag = previous?.dataset?.tasteTag;
      host.replaceChildren(...children);
      if (wasInside && !overlay.contains(document.activeElement) && isTopArtModal(overlay)) {
        const equivalent = (label || tag) && getTabbableElements(host).find((el) =>
          tag ? el.dataset.tasteTag === tag : el.getAttribute('aria-label') === label);
        focus(equivalent || overlay);
      }
    },
    handleTab(e) {
      if (e.key !== 'Tab' || e.altKey || e.ctrlKey || e.metaKey) return false;
      const stops = getTabbableElements(overlay);
      const current = stops.indexOf(document.activeElement);
      if (current < 0 || (e.shiftKey ? current === 0 : current === stops.length - 1)) {
        e.preventDefault();
        focus((e.shiftKey ? stops.at(-1) : stops[0]) || overlay);
      }
      e.stopPropagation();
      return true;
    },
  };
}

function attachThumbFallback(imgEl, fullUrl) {
  if (!fullUrl) return;
  imgEl.addEventListener('error', () => {
    if (!imgEl.dataset.fb) {
      imgEl.dataset.fb = '1';
      imgEl.src = fullUrl;
    }
  });
}

function applyStageAspectRatio(stageEl, item, fullEl) {
  const w = Number(item?.width) || 1536;
  const h = Number(item?.height) || 1024;
  const ratio = w > 0 && h > 0 ? (w / h) : 1.5;
  stageEl.style.setProperty('--lb-ratio', ratio.toFixed(4));
  stageEl.style.aspectRatio = `${w} / ${h}`;
  const syncNatural = () => {
    if (fullEl.naturalWidth > 0 && fullEl.naturalHeight > 0) {
      const nr = fullEl.naturalWidth / fullEl.naturalHeight;
      stageEl.style.setProperty('--lb-ratio', nr.toFixed(4));
      stageEl.style.aspectRatio = `${fullEl.naturalWidth} / ${fullEl.naturalHeight}`;
    }
  };
  fullEl.addEventListener('load', syncNatural);
  if (fullEl.complete && fullEl.naturalWidth > 0) syncNatural();
}

function originalArtStage(item, label, overlay) {
  const full = el('img', { class: 'spm-lb-prev-full', alt: label || '曲绘' });
  const status = el('span', { role: 'status' });
  const retry = el('button', { type: 'button', onclick: () => {
    if (retry.getAttribute('aria-disabled') === 'true') return;
    retry.setAttribute('aria-disabled', 'true');
    status.textContent = '正在重试原图…';
    full.removeAttribute('src');
    full.src = item.url;
  } }, '重试原图');
  const error = el('div', { class: 'spm-lb-image-retry', hidden: true }, status, retry);
  const stage = el('div', { class: 'spm-lb-prev-stage', onclick: (e) => e.stopPropagation() }, full, error);
  applyStageAspectRatio(stage, item, full);
  const sync = () => {
    if (!stage.isConnected || !full.complete) return;
    if (!full.naturalWidth) {
      full.hidden = true;
      error.hidden = false;
      retry.removeAttribute('aria-disabled');
      status.textContent = '原图暂时读不到';
      return;
    }
    if (document.activeElement === retry && isTopArtModal(overlay)) {
      overlay.focus({ preventScroll: true });
    }
    error.hidden = true;
    full.hidden = false;
  };
  full.addEventListener('error', sync);
  full.addEventListener('load', sync);
  full.src = item.url;
  return { root: stage, image: full, sync };
}

/**
 * 全站统一曲绘无框大图速览底座（供曲绘画册共用）：
 * - 单层通透雾底，直接加载原图展示，不再先垫缩略图再叠层切换；
 * - 按原图真实宽高比撑满可用视口，横竖方图零裁切；
 * - 左右键翻页，点任意空白、按一次 Esc 或空格即刻关闭。
 */
export function openSharedArtViewer({
  items = [],
  initialIndex = 0,
  formatMeta = (im, idx, total) => [ `${idx + 1} / ${total}`, im.title, im.artist, im.style_label || im.label ].filter(Boolean).join(' · '),
  renderActions = () => [],
  onClose = null,
} = {}) {
  if (!Array.isArray(items) || !items.length) return null;
  closeSharedArtViewer();

  let idx = Math.max(0, Math.min(items.length - 1, Number(initialIndex) || 0));
  let closed = false;
  const openedAt = Date.now();
  const overlay = el('div', {
    class: 'spm-lb spm-gal-viewer', role: 'dialog', 'aria-modal': 'true', 'aria-label': '曲绘速览', tabindex: '-1',
  });
  const modalFocus = artModalFocus(overlay);

  const close = () => {
    if (closed) return;
    closed = true;
    abandonStage();
    if (activeViewerCloser === close) activeViewerCloser = null;
    document.removeEventListener('keydown', onKeyDown, true);
    document.removeEventListener('keyup', onKeyUp, true);
    overlay.classList.add('is-leaving');
    modalFocus.restore();
    setTimeout(() => overlay.remove(), 140);
    onClose?.();
  };
  activeViewerCloser = close;

  let paintVersion = 0;
  let pendingStage = null;
  const abandonStage = () => {
    pendingStage?.image.removeAttribute('src');
    pendingStage = null;
  };
  let shown = null;
  const loadStatus = el('span', { class: 'spm-lb-prev-status', role: 'status', hidden: true });
  function show(item, target, stage) {
    shown = { item, stage };
    loadStatus.hidden = true;
    loadStatus.textContent = '';
    const actsHost = el('div', { class: 'spm-lb-prev-acts' });
    const refreshActs = () => {
      const built = renderActions(item, { close, repaint: paint, refreshActs }) || [];
      modalFocus.replace(actsHost, ...built.filter(Boolean));
    };
    refreshActs();

    modalFocus.replace(overlay, ...[
      stage.root,
      loadStatus,
      items.length > 1 ? el('button', {
        type: 'button', class: 'spm-lb-nav spm-lb-prev', 'aria-label': '上一张',
        onclick: (e) => { e.stopPropagation(); idx = (idx - 1 + items.length) % items.length; paint(); },
      }, spIcon('chevronLeft')) : null,
      items.length > 1 ? el('button', {
        type: 'button', class: 'spm-lb-nav spm-lb-next', 'aria-label': '下一张',
        onclick: (e) => { e.stopPropagation(); idx = (idx + 1) % items.length; paint(); },
      }, spIcon('chevronRight')) : null,
      el('div', { class: 'spm-lb-dock spm-lb-prev-bar', onclick: (e) => e.stopPropagation() },
        el('span', { class: 'spm-lb-prev-meta' }, formatMeta(item, target, items.length)),
        actsHost),
    ].filter(Boolean));
    stage.sync();
  }

  function paint() {
    if (closed || !items.length) { close(); return; }
    if (idx >= items.length) idx = items.length - 1;
    const target = idx;
    const item = items[target];
    const version = ++paintVersion;
    abandonStage();
    if (item === shown?.item) {
      show(item, target, shown.stage);
      return;
    }
    const stage = originalArtStage(item, item.title || item.label, overlay);
    if (!shown?.stage.image.naturalWidth) {
      show(item, target, stage);
      return;
    }
    // 下一张用真正原图解码，期间保留同一幅可读原图、标题和操作。
    loadStatus.hidden = false;
    loadStatus.textContent = `正在读取第 ${target + 1} 张原图…`;
    pendingStage = stage;
    const finish = () => {
      if (closed || version !== paintVersion) return;
      pendingStage = null;
      show(item, target, stage);
    };
    void stage.image.decode().then(finish, finish);
  }

  function onKeyDown(e) {
    if (closed || e.isComposing || e.keyCode === 229) return;
    if (!isTopArtModal(overlay) || modalFocus.handleTab(e)) return;
    if (e.target?.closest?.('button') && (e.key === 'Enter' || e.code === 'Space')) return;
    if (e.key === 'Escape' || (e.code === 'Space' && !e.repeat && Date.now() - openedAt > 180)) {
      e.preventDefault(); e.stopPropagation(); close();
    } else if (e.key === 'ArrowRight' && items.length > 1) {
      e.preventDefault(); e.stopPropagation(); idx = (idx + 1) % items.length; paint();
    } else if (e.key === 'ArrowLeft' && items.length > 1) {
      e.preventDefault(); e.stopPropagation(); idx = (idx - 1 + items.length) % items.length; paint();
    }
  }

  function onKeyUp(e) {
    if (closed || !isTopArtModal(overlay) || e.target?.closest?.('button')) return;
    if (e.code === 'Space' && Date.now() - openedAt >= 240) {
      e.preventDefault(); e.stopPropagation(); close();
    }
  }

  let swipeStart = null;
  const atNormalZoom = () => (window.visualViewport?.scale || 1) <= 1.01;
  overlay.addEventListener('touchstart', (e) => {
    swipeStart = null;
    if (items.length < 2 || e.touches.length !== 1 || !atNormalZoom()
        || !e.target.closest?.('.spm-lb-prev-stage') || !isTopArtModal(overlay)) return;
    const { identifier, clientX: x, clientY: y } = e.touches[0];
    swipeStart = { identifier, x, y };
  }, { passive: true });
  overlay.addEventListener('touchcancel', () => { swipeStart = null; }, { passive: true });
  overlay.addEventListener('touchend', (e) => {
    const start = swipeStart;
    swipeStart = null;
    if (!start || closed || e.touches.length || !atNormalZoom() || !isTopArtModal(overlay)) return;
    const end = Array.from(e.changedTouches).find((touch) => touch.identifier === start.identifier);
    if (!end) return;
    const dx = end.clientX - start.x;
    const dy = end.clientY - start.y;
    if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    idx = (idx + (dx < 0 ? 1 : -1) + items.length) % items.length;
    paint();
  }, { passive: true });

  overlay.onclick = (e) => { if (e.target === overlay) close(); };
  document.addEventListener('keydown', onKeyDown, true);
  document.addEventListener('keyup', onKeyUp, true);
  paint();
  document.body.append(overlay);
  modalFocus.focus();
  return { close, repaint: paint };
}

export function openSongArtLightbox({ song, archived = false, onRedrawMore = null } = {}) {
  closeSongArtLightbox();
  if (!song?.id) return;

  const targetSongId = String(song.id);
  let showArchived = archived;
  let allImages = [];
  let coverId = 0;
  let archivedCount = 0;
  let idx = 0;
  let initialAligned = false;
  let inFlight = 0;
  let suppressStateEcho = 0;
  let closed = false;
  let loading = true;
  let reading = false;
  let readError = '';
  let repairOpen = false;
  let tasteOpen = false;
  let repairBusy = false;
  const repairDrafts = new Map();
  const latestTasteWrites = new Map();
  let resolvedSongTitle = String(song.title || '').trim();
  const openedAt = Date.now();

  const overlay = el('div', {
    class: 'spm-lb spm-lb-quick',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': `${resolvedSongTitle || '本曲'}曲绘速览`,
    tabindex: '-1',
  });
  const modalFocus = artModalFocus(overlay);
  document.body.append(overlay);

  const visibleList = () => allImages.filter((im) => (showArchived ? Boolean(im.archived) : !im.archived));
  const visibleImageId = () => Number(visibleList()[idx]?.image_id) || 0;
  const syncFromMeta = () => Number(songArtMeta().imageId) || 0;
  // A delayed receipt can remove or reorder an earlier image. Keep the image the user
  // is looking at when it lands, not the old index; if it disappeared, stay near its slot.
  const restoreSelection = (imageId, list = visibleList()) => {
    const match = imageId ? list.findIndex((im) => Number(im.image_id) === imageId) : -1;
    idx = match >= 0 ? match : Math.max(0, Math.min(idx, list.length - 1));
  };

  function close() {
    if (closed) return;
    closed = true;
    if (activeCloser === close) activeCloser = null;
    unsub();
    document.removeEventListener('keydown', onKeyDown, true);
    document.removeEventListener('keyup', onKeyUp, true);
    overlay.classList.add('is-leaving');
    modalFocus.restore();
    setTimeout(() => overlay.remove(), 140);
  }
  activeCloser = close;

  function selectAt(nextIdx, { syncStage = true } = {}) {
    const list = visibleList();
    if (!list.length) return;
    idx = (nextIdx + list.length) % list.length;
    const im = list[idx];
    if (syncStage && im && !im.archived) {
      suppressStateEcho += 1;
      void Promise.resolve(selectSongArt(Number(im.image_id), targetSongId)).then((out) => {
        if (out?.ok === false && out.error) toast(out.error, 'error');
      }).finally(() => {
        suppressStateEcho = Math.max(0, suppressStateEcho - 1);
      });
    }
    render();
  }

  async function refresh() {
    if (closed || reading) return;
    reading = true;
    inFlight += 1;
    try {
      const res = await loadSongArtImages({ songId: targetSongId, includeArchived: true });
      if (closed) return;
      loading = false;
      if (res?.ok === false || res?.fetchFailed) {
        readError = res.accessDenied ? '暂时无权查看这些曲绘' : '曲绘列表暂时读不到';
        if (res.accessDenied) {
          allImages = [];
          coverId = 0;
          archivedCount = 0;
          idx = 0;
          initialAligned = false;
          repairOpen = tasteOpen = false;
          repairDrafts.clear();
        }
        render();
        return;
      }
      readError = '';
      const visibleId = visibleImageId();
      allImages = Array.isArray(res.images) ? res.images : [];
      if (!resolvedSongTitle && allImages[0]?.song_title) {
        resolvedSongTitle = String(allImages[0].song_title).trim();
        if (resolvedSongTitle) overlay.setAttribute('aria-label', `${resolvedSongTitle}曲绘速览`);
      }
      coverId = Number(res.coverImageId) || 0;
      archivedCount = Number(res.archivedCount) || allImages.filter((im) => im.archived).length;
      const activeList = allImages.filter((im) => !im.archived);
      if (!activeList.length && archivedCount > 0) showArchived = true;
      const list = visibleList();
      if (!initialAligned && list.length > 0) {
        initialAligned = true;
        const curShown = syncFromMeta();
        const hitIdx = curShown ? list.findIndex((im) => Number(im.image_id) === curShown) : 0;
        idx = hitIdx >= 0 ? hitIdx : 0;
      } else {
        restoreSelection(visibleId, list);
      }
      render();
    } finally {
      reading = false;
      inFlight = Math.max(0, inFlight - 1);
    }
  }

  const makeReadRetry = (withImage = false) => el('button', {
    type: 'button', class: withImage ? 'spm-lb-pill spm-lb-list-retry' : 'spm-lb-pill', 'aria-label': '重新读取曲绘',
    title: readError,
    onclick: (e) => {
      e.stopPropagation();
      if (reading) return;
      e.currentTarget.setAttribute('aria-disabled', 'true');
      void refresh();
    },
  }, '重新读取曲绘');

  async function doSetCover(im) {
    const iid = Number(im.image_id);
    const nextId = coverId === iid ? 0 : iid;
    inFlight += 1;
    try {
      const out = await setSongArtCover(nextId, targetSongId);
      if (out?.ok === false && out.error) { toast(out.error, 'error'); return; }
      coverId = nextId;
      for (const x of allImages) x.is_cover = nextId > 0 && Number(x.image_id) === nextId;
      if (nextId && im.archived) {
        im.archived = false;
        archivedCount = allImages.filter((x) => x.archived).length;
        showArchived = false;
      }
      toast(nextId ? '已设为默认主封面' : '已取消主封面锁定');
      render();
    } finally {
      inFlight = Math.max(0, inFlight - 1);
    }
  }


  async function doArchive(im, archived) {
    const iid = Number(im.image_id);
    inFlight += 1;
    try {
      const out = await archiveSongArtImage(iid, archived, targetSongId);
      if (out?.ok === false && out.error) { toast(out.error, 'error'); return; }
      const visibleId = visibleImageId();
      im.archived = archived;
      if (archived && coverId === iid) { coverId = 0; im.is_cover = false; }
      archivedCount = allImages.filter((x) => x.archived).length;
      if (!archived && showArchived && archivedCount === 0) showArchived = false;
      const list = visibleList();
      if (!list.length) {
        if (!showArchived && archivedCount > 0) showArchived = true;
        else { close(); return; }
      }
      restoreSelection(visibleId);
      toast(archived ? '已隐藏这张曲绘' : '已恢复到曲绘列表');
      render();
    } finally {
      inFlight = Math.max(0, inFlight - 1);
    }
  }

  async function doDelete(im) {
    const iid = Number(im.image_id);
    const yes = await confirmDialog('彻底删除这张曲绘？', {
      detail: '删除后不可恢复；如果只想移出轮播，点「隐藏」即可随时找回。',
      confirm: '彻底删除',
      destructive: true,
    });
    if (!yes || closed) return;
    inFlight += 1;
    try {
      const out = await deleteSongArtImage(iid, targetSongId);
      if (out?.ok === false && out.error) { toast(out.error, 'error'); return; }
      const visibleId = visibleImageId();
      allImages = allImages.filter((x) => Number(x.image_id) !== iid);
      if (coverId === iid) coverId = 0;
      archivedCount = allImages.filter((x) => x.archived).length;
      if (showArchived && archivedCount === 0) showArchived = false;
      if (!visibleList().length) { close(); return; }
      restoreSelection(visibleId);
      toast('已彻底删除这张曲绘');
      render();
    } finally {
      inFlight = Math.max(0, inFlight - 1);
    }
  }

  function closeRepairPanel() {
    const returnFocus = document.activeElement?.closest?.('.spm-lb-repair');
    repairOpen = false;
    render();
    if (returnFocus && isTopArtModal(overlay)) {
      overlay.querySelector('[data-repair-toggle]')?.focus({ preventScroll: true });
    }
  }

  function render() {
    if (closed) return;
    const closeBtn = el('button', {
      type: 'button', class: 'spm-lb-top-x', 'aria-label': '关闭速览', onclick: close,
    }, spIcon('close'));

    if (loading) {
      modalFocus.replace(overlay, closeBtn, el('div', { class: 'spm-lb-empty' }, '正在铺开曲绘…'));
      return;
    }
    const list = visibleList();
    if (!list.length) {
      modalFocus.replace(overlay, closeBtn, el('div', { class: 'spm-lb-empty' },
        el('span', { role: 'status' }, readError || '还没有可展示的曲绘'),
        readError ? ' ' : null, readError ? makeReadRetry() : null));
      return;
    }
    if (idx >= list.length) idx = list.length - 1;
    const im = list[idx];
    const iid = Number(im.image_id);
    const isCover = coverId === iid && !im.archived;
    const shortStyle = im.style_label || (im.label ? String(im.label).split(' · ').pop() : '');
    const carrySongLabel = song.isCarryOver ? (resolvedSongTitle || im.song_title || '') : '';

    const stageEl = originalArtStage(im, im.label, overlay).root;

    const prevBtn = list.length > 1 ? el('button', {
      type: 'button', class: 'spm-lb-nav spm-lb-prev', 'aria-label': '上一张',
      onclick: (e) => { e.stopPropagation(); selectAt(idx - 1); },
    }, spIcon('chevronLeft')) : null;
    const nextBtn = list.length > 1 ? el('button', {
      type: 'button', class: 'spm-lb-nav spm-lb-next', 'aria-label': '下一张',
      onclick: (e) => { e.stopPropagation(); selectAt(idx + 1); },
    }, spIcon('chevronRight')) : null;

    const strip = list.length > 1
      ? el('div', { class: 'spm-lb-strip', role: 'tablist', 'aria-label': '本曲曲绘缩略条' },
          ...list.map((item, i) => {
            const mImg = el('img', { src: item.thumb_url || item.url, alt: `第 ${i + 1} 张` });
            attachThumbFallback(mImg, item.url);
            return el('button', {
              type: 'button',
              role: 'tab',
              class: `spm-lb-mini${i === idx ? ' is-active' : ''}`,
              'aria-selected': String(i === idx),
              onclick: (e) => { e.stopPropagation(); selectAt(i); },
            }, mImg);
          }))
      : null;

    const metaSpan = el('span', { class: 'spm-lb-prev-meta num' },
      [list.length > 1 ? `${idx + 1}/${list.length}` : '', carrySongLabel, shortStyle].filter(Boolean).join(' · ') || '曲绘');

    const actNodes = im.archived
      ? [
        el('button', {
          type: 'button', class: 'spm-lb-pill is-apply',
          onclick: (e) => { e.stopPropagation(); void doArchive(im, false); },
        }, spIcon('undo'), '恢复'),
        el('button', {
          type: 'button', class: 'spm-lb-ico is-danger', 'aria-label': '彻底删除',
          onclick: (e) => { e.stopPropagation(); void doDelete(im); },
        }, spIcon('trash')),
      ]
      : [
        el('button', {
          type: 'button',
          class: `spm-lb-ico${isCover ? ' is-on' : ''}`,
          'aria-label': isCover ? '取消默认主封面' : '设为默认主封面',
          onclick: (e) => { e.stopPropagation(); void doSetCover(im); },
        }, spIcon('pin')),
        el('button', {
          type: 'button',
          class: `spm-lb-pill${tasteOpen || ((im.taste_tags?.length || 0) + (im.defect_tags?.length || 0)) > 0 ? ' is-on' : ''}`,
          'aria-label': '标感觉快标',
          'aria-expanded': String(tasteOpen),
          onclick: (e) => {
            e.stopPropagation();
            tasteOpen = !tasteOpen;
            if (tasteOpen) repairOpen = false;
            render();
          },
        }, ((im.taste_tags?.length || 0) + (im.defect_tags?.length || 0)) > 0
          ? `标感觉·${(im.taste_tags?.length || 0) + (im.defect_tags?.length || 0)}`
          : '标感觉'),
        el('button', {
          type: 'button',
          class: `spm-lb-ico${repairOpen ? ' is-on' : ''}`,
          'aria-label': '局部无痕修补',
          'data-repair-toggle': '',
          'aria-expanded': String(repairOpen),
          onclick: (e) => {
            e.stopPropagation();
            repairOpen = !repairOpen;
            if (repairOpen) tasteOpen = false;
            render();
            if (repairOpen) overlay.querySelector('.spm-lb-repair-input')?.focus?.();
          },
        }, spIcon('edit')),
        el('button', {
          type: 'button', class: 'spm-lb-ico', 'aria-label': '隐藏这张曲绘',
          onclick: (e) => { e.stopPropagation(); void doArchive(im, true); },
        }, spIcon('eyeOff')),
        el('button', {
          type: 'button', class: 'spm-lb-ico is-danger', 'aria-label': '彻底删除',
          onclick: (e) => { e.stopPropagation(); void doDelete(im); },
        }, spIcon('trash')),
      ];

    let tasteBar = null;
    if (tasteOpen && !im.archived) {
      const curTaste = Array.isArray(im.taste_tags) ? im.taste_tags : [];
      const curDefects = Array.isArray(im.defect_tags) ? im.defect_tags : [];
      const toggleLbTag = async (kind, tag) => {
        const nextTaste = kind === 'taste'
          ? (curTaste.includes(tag) ? curTaste.filter((t) => t !== tag) : [...curTaste, tag])
          : curTaste;
        const nextDefects = kind === 'defect'
          ? (curDefects.includes(tag) ? curDefects.filter((t) => t !== tag) : [...curDefects, tag])
          : curDefects;
        const intent = {};
        latestTasteWrites.set(iid, intent);
        im.taste_tags = nextTaste;
        im.defect_tags = nextDefects;
        inFlight += 1;
        render();
        try {
          const out = await saveSongArtTasteTags(iid, {
            tasteTags: nextTaste, defectTags: nextDefects, songId: targetSongId,
            baseline: { taste_tags: curTaste, defect_tags: curDefects },
          });
          if (closed || latestTasteWrites.get(iid) !== intent) return;
          latestTasteWrites.delete(iid);
          if (out?.ok === false) toast(out.error || '快标没存上', 'error');
          if (Array.isArray(out?.taste_tags)) im.taste_tags = out.taste_tags;
          else if (out?.ok === false) im.taste_tags = curTaste;
          if (Array.isArray(out?.defect_tags)) im.defect_tags = out.defect_tags;
          else if (out?.ok === false) im.defect_tags = curDefects;
          render();
        } finally {
          inFlight = Math.max(0, inFlight - 1);
        }
      };
      tasteBar = el('div', { class: 'spm-lb-taste', onclick: (e) => e.stopPropagation() },
        el('div', { class: 'spm-taste-row' },
          ...POSITIVE_TASTE_TAGS.map((tag) => el('button', {
            type: 'button',
            class: 'spm-taste-chip is-pos',
            'data-taste-tag': `taste:${tag}`,
            'aria-pressed': String(curTaste.includes(tag)),
            onclick: () => void toggleLbTag('taste', tag),
          }, tag))),
        el('div', { class: 'spm-taste-row' },
          ...NEGATIVE_TASTE_TAGS.map((tag) => el('button', {
            type: 'button',
            class: 'spm-taste-chip is-neg',
            'data-taste-tag': `taste:${tag}`,
            'aria-pressed': String(curTaste.includes(tag)),
            onclick: () => void toggleLbTag('taste', tag),
          }, tag)),
          ...DEFECT_QUICK_TAGS.map((tag) => el('button', {
            type: 'button',
            class: 'spm-taste-chip is-neg',
            'data-taste-tag': `defect:${tag}`,
            'aria-pressed': String(curDefects.includes(tag)),
            onclick: () => void toggleLbTag('defect', tag),
          }, tag))), extraFeedback(curTaste, tag => toggleLbTag('taste', tag)));
    }

    let repairBar = null;
    if (repairOpen && !im.archived) {
      let composing = false;
      const rInput = el('input', {
        type: 'text',
        class: 'spm-lb-repair-input',
        value: repairDrafts.get(iid)?.value || '',
        placeholder: '哪里画歪了？例：删掉长椅上多余的手',
        'aria-label': '局部修补说明',
        maxlength: '260',
      });
      const rememberDraft = () => repairDrafts.set(iid, { value: rInput.value });
      const syncRepairControls = () => {
        const bar = overlay.querySelector('.spm-lb-repair');
        for (const button of bar?.querySelectorAll('button') || []) button.disabled = repairBusy;
        const submit = bar?.querySelector('.spm-lb-repair-row button');
        if (submit) submit.textContent = repairBusy ? '提交中…' : '修补';
      };
      const submitLbRepair = async () => {
        if (repairBusy || composing) return;
        const text = String(rInput.value || '').trim();
        if (!text) { rInput.focus(); return; }
        rememberDraft();
        const submitted = repairDrafts.get(iid);
        repairBusy = true;
        inFlight += 1;
        syncRepairControls(); // Do not replace a focused input just to mark its request pending.
        let closeSubmitted = false;
        try {
          const out = await repairSongArtImage(iid, text, targetSongId);
          if (closed) return;
          if (out?.ok === false) {
            toast(out.error || '局部修补提交失败', 'error');
          } else {
            // A receipt only consumes its own draft, not later edits or another image's text.
            if (repairDrafts.get(iid) === submitted) {
              repairDrafts.delete(iid);
              closeSubmitted = repairOpen && Number(visibleList()[idx]?.image_id) === iid;
            }
            toast('已排入局部修补，约 35 秒出图');
          }
        } finally {
          repairBusy = false;
          inFlight = Math.max(0, inFlight - 1);
          if (!closed && closeSubmitted) closeRepairPanel();
          else if (!closed) syncRepairControls();
        }
      };
      rInput.addEventListener('compositionstart', () => { composing = true; rememberDraft(); });
      rInput.addEventListener('compositionend', () => { composing = false; rememberDraft(); });
      rInput.addEventListener('input', rememberDraft);
      rInput.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (composing || e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Escape') { e.preventDefault(); closeRepairPanel(); return; }
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void submitLbRepair(); }
      });
      repairBar = el('div', { class: 'spm-lb-repair', onclick: (e) => e.stopPropagation() },
        el('div', { class: 'spm-lb-repair-chips' },
          ...REPAIR_QUICK_CHIPS.map(([promptText, shortLabel]) => el('button', {
            type: 'button',
            class: 'spm-lb-pill',
            disabled: repairBusy || null,
            onclick: () => {
              rInput.value = promptText;
              rememberDraft();
              rInput.focus();
            },
          }, shortLabel))),
        el('div', { class: 'spm-lb-repair-row' },
          rInput,
          el('button', {
            type: 'button',
            class: 'spm-lb-pill is-apply',
            disabled: repairBusy || null,
            onclick: () => { void submitLbRepair(); },
          }, repairBusy ? '提交中…' : '修补')));
    }

    const activeLen = allImages.length - archivedCount;
    const archToggle = archivedCount > 0 && activeLen > 0
      ? el('button', {
          type: 'button', class: 'spm-lb-pill',
          onclick: (e) => { e.stopPropagation(); showArchived = !showArchived; idx = 0; render(); },
        }, showArchived ? `返回 ${activeLen}` : `已隐 ${archivedCount}`)
      : null;

    const redrawBtn = onRedrawMore && !showArchived && list.length === 1
      ? el('button', {
          type: 'button', class: 'spm-lb-pill',
          onclick: (e) => { e.stopPropagation(); close(); onRedrawMore(); },
        }, spIcon('sparkles'), '再画')
      : null;

    const dock = el('div', { class: 'spm-lb-dock', onclick: (e) => e.stopPropagation() },
      ...[strip, metaSpan, ...actNodes, archToggle, redrawBtn].filter(Boolean));

    modalFocus.replace(overlay, ...[
      closeBtn,
      readError ? makeReadRetry(true) : null,
      stageEl,
      prevBtn,
      nextBtn,
      tasteBar,
      repairBar,
      dock,
    ].filter(Boolean));
  }

  function onKeyDown(e) {
    if (closed || e.isComposing || e.keyCode === 229) return;
    if (!isTopArtModal(overlay) || modalFocus.handleTab(e)) return;
    if (e.target?.closest?.('input, textarea')) return;
    if (e.key === 'Escape' && e.target?.closest?.('.spm-lb-repair')) {
      e.preventDefault(); e.stopPropagation(); closeRepairPanel(); return;
    }
    if (e.target?.closest?.('button') && (e.key === 'Enter' || e.code === 'Space')) return;
    if (e.key === 'Escape' || e.key === 'Enter' || (e.code === 'Space' && !e.repeat && Date.now() - openedAt > 180)) {
      e.preventDefault(); e.stopPropagation(); close(); return;
    }
    const list = visibleList();
    if (e.key === 'ArrowRight' && list.length > 1) { e.preventDefault(); e.stopPropagation(); selectAt(idx + 1); return; }
    if (e.key === 'ArrowLeft' && list.length > 1) { e.preventDefault(); e.stopPropagation(); selectAt(idx - 1); return; }
    const cur = list[idx];
    if (!cur) return;
    if ((e.key === 'p' || e.key === 'P') && !cur.archived) { e.preventDefault(); e.stopPropagation(); void doSetCover(cur); return; }
    if (e.key === 'Backspace' || e.key === 'Delete') {
      e.preventDefault(); e.stopPropagation();
      if (e.shiftKey) void doDelete(cur);
      else void doArchive(cur, !cur.archived);
    }
  }

  function onKeyUp(e) {
    if (closed || !isTopArtModal(overlay) || e.target?.closest?.('button, input, textarea')) return;
    if (e.code === 'Space' && Date.now() - openedAt >= 240) {
      e.preventDefault(); e.stopPropagation(); close();
    }
  }

  const unsub = subscribeSongArtState(() => {
    if (!closed && !inFlight && !suppressStateEcho && !repairOpen && !tasteOpen) void refresh();
  });

  overlay.addEventListener('click', (e) => {
    if (e.target === overlay) close();
  });
  document.addEventListener('keydown', onKeyDown, true);
  document.addEventListener('keyup', onKeyUp, true);
  render();
  modalFocus.focus();
  void refresh();
}
