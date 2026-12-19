// 箱庭主对话通用地点地图模块（Web 桌面 / 手机 / 气泡对话统一复用）
// - 首屏直出同源认证真实街道底图 + 准确标点 + 可选「家」参照点与步行方向距离
// - 仅本人端读取家参照，区分已存位置和估算。地址、家坐标不进消息或导航链接。
import { el } from '../lib.js';
import { formatHomeRelation, haversineMeters, retryFailedTiles } from './map-tiles.js';
import { createPlaceMapCanvas } from './place-map-canvas.js';

// 同屏地图共享在途读取，不跨会话缓存本人的位置。
let homeRefPromise = null;
const homeListeners = new Set();

function notifyHomeRef(next) {
  for (const fn of homeListeners) {
    try { fn(next); } catch { /* ignore */ }
  }
}

async function fetchOwnerHomeRef() {
  if (!homeRefPromise) {
    homeRefPromise = (async () => {
      const unavailable = { available: false, ownerAllowed: false };
      try {
        const res = await fetch('/api/map/home-ref', { credentials: 'same-origin' });
        if (!res.ok) return unavailable;
        const data = await res.json();
        if (data?.available === true && Number.isFinite(data.lat) && Number.isFinite(data.lon)) {
          return { available: true, ownerAllowed: true, estimated: data.estimated === true, lat: data.lat, lon: data.lon };
        }
        return { available: false, ownerAllowed: data?.available === false };
      } catch {
        return unavailable;
      } finally {
        homeRefPromise = null;
      }
    })();
  }
  return homeRefPromise;
}

async function saveFormalHomeAnchor(lat, lon) {
  const res = await fetch('/api/space/review/place-anchors', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Hakoniwa-Request': '1' },
    body: JSON.stringify({ id: 'home', name: '家', lat, lon, radius_m: 65, is_home: true }),
  });
  if (!res.ok || (await res.json())?.ok !== true) throw new Error('保存家位置失败');
  notifyHomeRef({ available: true, ownerAllowed: true, label: '家', lat, lon });
}

export function normalizePlaceMapCard(raw) {
  if (!raw || raw.type !== 'place_map' || !Array.isArray(raw.places)) return null;
  const places = [];
  for (let i = 0; i < raw.places.length; i += 1) {
    const p = raw.places[i];
    if (!p || typeof p !== 'object') continue;
    const lat = Number(p.lat);
    const lon = Number(p.lon ?? p.lng);
    const name = String(p.name || p.title || '').trim();
    if (!name || !Number.isFinite(lat) || !Number.isFinite(lon)) continue;
    if (lat < -85 || lat > 85 || lon < -180 || lon > 180) continue;
    places.push({
      id: String(p.id || `p${i + 1}`),
      name,
      lat,
      lon,
      address: String(p.address || '').trim(),
      note: String(p.note || '').trim(),
      tag: String(p.tag || '').trim(),
      url: typeof p.url === 'string' && /^https?:\/\//i.test(p.url) ? p.url : '',
      primary: Boolean(p.primary),
    });
  }
  if (!places.length) return null;
  const primary = places.find((p) => p.primary) || places[0];
  return {
    id: String(raw.id || 'place_map'),
    title: String(raw.title || primary.name).trim(),
    subtitle: String(raw.subtitle || '').trim(),
    zoom: Number.isFinite(Number(raw.zoom)) ? Number(raw.zoom) : null,
    showHome: raw.show_home !== false,
    places,
    primaryId: primary.id,
  };
}

/** 仅构造纯目的地导航外链，严禁拼入用户位置、家坐标或起点参数。 */
export function buildDestinationNavUrls(place) {
  const lat = place.lat.toFixed(6);
  const lon = place.lon.toFixed(6);
  const q = encodeURIComponent(place.name);
  return {
    google: `https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}`,
    apple: `https://maps.apple.com/?daddr=${lat},${lon}&q=${q}`,
  };
}

async function copyDestCoords(place, notify) {
  const text = `${place.lat.toFixed(6)}, ${place.lon.toFixed(6)}`;
  try {
    await navigator.clipboard.writeText(text);
    notify?.('已复制目的地坐标');
  } catch {
    notify?.(`目的地坐标：${text}`);
  }
}

/**
 * @param {any} rawCard
 * @param {{ compact?: boolean; toast?: ((message: string, kind?: string) => void) | null }} [opts]
 */
export function createPlaceMapCard(rawCard, { compact = false, toast = null } = {}) {
  const card = normalizePlaceMapCard(rawCard);
  if (!card) return null;

  let selectedId = card.primaryId;
  let homeRef = null;
  let tempHome = null;
  let ownerAllowed = false;
  let savingHome = false;
  let showHome = card.showHome;
  let pickingHome = false;
  let tilesUnavailable = false;
  let lastPillMode = '';
  let activeDialog = null;
  let modalCanvas = null;
  let destroyed = false;

  const activeHome = () => tempHome || homeRef;
  const selectedPlace = () => card.places.find((p) => p.id === selectedId) || card.places[0];

  const root = el('section', {
    class: `hk-place-map${compact ? ' is-compact' : ''}`,
    'aria-label': `地点地图：${card.title}`,
    'data-place-map-id': card.id,
  });

  // 地图区 + 浮层胶囊
  const viewport = el('div', { class: 'hk-pm-viewport' });
  const statusPill = el('div', { class: 'hk-pm-pill hk-pm-status', hidden: true });
  const styleBtn = el('button', { type: 'button', class: 'hk-pm-btn', 'data-pm-act': 'style' });
  const homeBtn = el('button', { type: 'button', class: 'hk-pm-btn', 'data-pm-act': 'home' });
  const expandBtn = el('button', {
    type: 'button', class: 'hk-pm-btn is-strong', 'data-pm-act': 'expand', 'aria-label': '放大查看地图',
    onclick: () => openExpandedDialog(),
  }, '放大');

  const controls = el('div', { class: 'hk-pm-hud hk-pm-hud-tr' },
    styleBtn,
    homeBtn,
    el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '放大一级', 'data-pm-act': 'zoom-in', onclick: () => inlineCanvas.zoomIn() }, '+'),
    el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '缩小一级', 'data-pm-act': 'zoom-out', onclick: () => inlineCanvas.zoomOut() }, '−'),
    el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '复位视野', 'data-pm-act': 'fit', onclick: () => inlineCanvas.fitView({ includeHome: true, animate: true }) }, '复位'),
    expandBtn,
  );

  const hudTop = el('div', { class: 'hk-pm-hud-top' }, controls);

  const placesBar = el('div', { class: 'hk-pm-places', role: 'tablist', 'aria-label': '切换地点标点', hidden: card.places.length <= 1 });
  const infoBar = el('div', { class: 'hk-pm-info' });

  function syncStyleLabel() {
    const isDark = inlineCanvas.getStyle() === 'dark';
    const label = isDark ? '浅色' : '深色';
    const aria = isDark ? '切换浅色地图' : '切换深色地图';
    styleBtn.textContent = label;
    styleBtn.setAttribute('aria-label', aria);
    if (activeDialog?.style) {
      activeDialog.style.textContent = label;
      activeDialog.style.setAttribute('aria-label', aria);
    }
  }

  function renderStatusPill(pillEl, mode) {
    if (!pillEl) return;
    if (mode === 'picking') {
      pillEl.hidden = false;
      pillEl.className = 'hk-pm-pill hk-pm-status is-picking';
      pillEl.replaceChildren(
        el('span', {}, '在地图上点一下标出「家」'),
        el('button', {
          type: 'button', class: 'hk-pm-inline-act', 'data-pm-act': 'cancel-pick-home',
          onclick: togglePicking,
        }, '取消'),
      );
      return;
    }
    if (mode === 'warn') {
      pillEl.hidden = false;
      pillEl.className = 'hk-pm-pill hk-pm-status is-warn';
      pillEl.replaceChildren(
        el('span', {}, '底图暂时不可用 · 已切回经纬网格'),
        el('button', {
          type: 'button', class: 'hk-pm-inline-act', 'data-pm-act': 'retry-tiles',
          onclick: () => { retryFailedTiles(); tilesUnavailable = false; syncStatusPill(); inlineCanvas.reloadTiles(); modalCanvas?.reloadTiles(); },
        }, '重试'),
      );
      return;
    }
    pillEl.hidden = true;
    pillEl.className = 'hk-pm-pill hk-pm-status';
    pillEl.textContent = '';
  }

  function syncStatusPill(force = false) {
    const mode = pickingHome ? 'picking' : (tilesUnavailable ? 'warn' : '');
    if (!force && mode === lastPillMode) return;
    lastPillMode = mode;
    renderStatusPill(statusPill, mode);
    if (activeDialog?.statusPill) renderStatusPill(activeDialog.statusPill, mode);
  }

  function syncHomeButton() {
    const h = activeHome();
    homeBtn.hidden = !ownerAllowed;
    if (h) {
      homeBtn.textContent = showHome ? '家 · 开' : '标出家';
      homeBtn.setAttribute('aria-pressed', String(showHome));
      homeBtn.classList.toggle('is-active', showHome);
      homeBtn.title = showHome ? '隐藏「家」参照点' : '在地图上显示「家」参照点';
    } else {
      homeBtn.textContent = pickingHome ? '点图中…' : '标出家';
      homeBtn.setAttribute('aria-pressed', String(pickingHome));
      homeBtn.classList.toggle('is-active', pickingHome);
      homeBtn.title = '在图上点一下家的位置，仅本次显示';
    }
    if (activeDialog) {
      const btn = activeDialog.home;
      btn.hidden = homeBtn.hidden;
      btn.title = homeBtn.title;
      btn.textContent = homeBtn.textContent;
      btn.classList.toggle('is-active', homeBtn.classList.contains('is-active'));
      btn.setAttribute('aria-pressed', homeBtn.getAttribute('aria-pressed'));
    }
  }

  function renderPlacesStrip(targetBar) {
    if (card.places.length <= 1) return;
    targetBar.replaceChildren(...card.places.map((p, idx) => el('button', {
      type: 'button',
      role: 'tab',
      'aria-selected': String(p.id === selectedId),
      class: `hk-pm-place-chip${p.id === selectedId ? ' is-selected' : ''}`,
      'data-place-id': p.id,
      onclick: () => selectPlace(p.id, true),
    }, el('span', { class: 'hk-pm-chip-num' }, String(idx + 1)), el('span', {}, p.name))));
  }

  function buildInfoNodes(place) {
    const nav = buildDestinationNavUrls(place);
    const h = showHome ? activeHome() : null;
    const rel = h ? formatHomeRelation(h, place) : null;
    const isFarHome = Boolean(h && haversineMeters(h.lat, h.lon, place.lat, place.lon) > 20_000);

    const headLine = el('div', { class: 'hk-pm-info-head' },
      el('strong', { class: 'hk-pm-name' }, place.name),
      place.tag ? el('span', { class: 'hk-pm-tag' }, place.tag) : null,
      rel ? el('span', { class: 'hk-pm-home-rel', 'data-pm-home-rel': '1' }, rel.detailText + (h.estimated ? '（家为估算位置）' : '')) : null,
    );

    const metaParts = [place.address, place.note || (card.places.length === 1 ? card.subtitle : '')].filter(Boolean);
    const metaLine = metaParts.length
      ? el('p', { class: 'hk-pm-meta' }, metaParts.join(' · '))
      : null;

    const actions = el('div', { class: 'hk-pm-actions' },
      el('a', {
        class: 'hk-pm-nav-btn is-primary',
        href: nav.google,
        target: '_blank',
        rel: 'noopener noreferrer',
        'data-pm-nav': 'google',
      }, 'Google 地图导航 ↗'),
      el('a', {
        class: 'hk-pm-nav-btn',
        href: nav.apple,
        target: '_blank',
        rel: 'noopener noreferrer',
        'data-pm-nav': 'apple',
      }, 'Apple 地图 ↗'),
      place.url ? el('a', { class: 'hk-pm-nav-btn', href: place.url, target: '_blank', rel: 'noopener noreferrer' }, '官网 ↗') : null,
      el('button', {
        type: 'button', class: 'hk-pm-nav-btn is-quiet', 'data-pm-act': 'copy-coords',
        title: `${place.lat.toFixed(6)}, ${place.lon.toFixed(6)}`,
        onclick: () => void copyDestCoords(place, toast),
      }, '复制坐标'),
      isFarHome ? el('button', {
        type: 'button', class: 'hk-pm-nav-btn is-quiet',
        onclick: () => { inlineCanvas.fitView({ includeHome: true, forceHome: true, animate: true }); modalCanvas?.fitView({ includeHome: true, forceHome: true, animate: true }); },
      }, '同框看家') : null,
      h?.estimated && ownerAllowed ? el('button', {
        type: 'button', class: 'hk-pm-nav-btn is-quiet', 'data-pm-act': 'adjust-home',
        onclick: togglePicking,
      }, pickingHome ? '取消校正' : '校正家的位置') : null,
      tempHome && ownerAllowed ? el('button', {
        type: 'button', class: 'hk-pm-nav-btn is-quiet', 'data-pm-act': 'save-home',
        onclick: async () => {
          if (savingHome || !tempHome || !ownerAllowed) return;
          savingHome = true;
          try {
            await saveFormalHomeAnchor(tempHome.lat, tempHome.lon);
            toast?.('已保存家的位置');
          } catch {
            toast?.('没能保存，仅本次显示', 'error');
          } finally {
            savingHome = false;
          }
        },
      }, '存为家') : null,
      tempHome ? el('button', {
        type: 'button', class: 'hk-pm-nav-btn is-quiet',
        onclick: () => { tempHome = null; inlineCanvas.setHomeRef(activeHome(), showHome, { refit: true }); modalCanvas?.setHomeRef(activeHome(), showHome, { refit: true }); syncAll(); },
      }, '清除标记') : null,
    );

    return [headLine, metaLine, actions].filter(Boolean);
  }

  function syncInfo() {
    const place = selectedPlace();
    renderPlacesStrip(placesBar);
    infoBar.replaceChildren(...buildInfoNodes(place));
    if (activeDialog?.placesBar) renderPlacesStrip(activeDialog.placesBar);
    if (activeDialog?.infoBar) activeDialog.infoBar.replaceChildren(...buildInfoNodes(place));
  }

  function syncAll() {
    syncStyleLabel();
    syncHomeButton();
    syncStatusPill();
    syncInfo();
  }

  function selectPlace(id, fly = true) {
    selectedId = id;
    inlineCanvas.selectPlace(id, { fly });
    modalCanvas?.selectPlace(id, { fly });
    syncInfo();
  }

  function handlePickedHome(ref) {
    pickingHome = false;
    tempHome = ref;
    showHome = true;
    inlineCanvas.setPickHomeMode(false);
    modalCanvas?.setPickHomeMode(false);
    inlineCanvas.setHomeRef(activeHome(), true, { refit: true });
    modalCanvas?.setHomeRef(activeHome(), true, { refit: true });
    syncAll();
  }

  function handleTileHealth(health) {
    // 两块画布交错回报时，保留故障直到一次回报没有任何失败或待加载瓦片。
    // 局部成功不能换掉正在点击的「重试」按钮。
    const next = health.failed > 0 || health.pending > 0;
    if (next !== tilesUnavailable) {
      tilesUnavailable = next;
      syncStatusPill();
    }
  }

  styleBtn.onclick = () => {
    const next = inlineCanvas.getStyle() === 'dark' ? 'light' : 'dark';
    inlineCanvas.setStyle(next, true);
    modalCanvas?.setStyle(next, true);
    syncStyleLabel();
  };

  function togglePicking() {
    if (!ownerAllowed) return;
    pickingHome = !pickingHome;
    inlineCanvas.setPickHomeMode(pickingHome);
    modalCanvas?.setPickHomeMode(pickingHome);
    syncAll();
  }

  homeBtn.onclick = () => {
    const h = activeHome();
    if (!h || pickingHome) return togglePicking();
    showHome = !showHome;
    inlineCanvas.setHomeRef(h, showHome, { refit: true });
    modalCanvas?.setHomeRef(h, showHome, { refit: true });
    syncAll();
  };

  const inlineCanvas = createPlaceMapCanvas({
    places: card.places,
    selectedId,
    homeRef: activeHome(),
    showHome,
    initialZoom: card.zoom,
    interactiveWheel: false,
    onSelectPlace: (p) => selectPlace(p.id, false),
    onPickHome: handlePickedHome,
    onTileHealth: handleTileHealth,
    onExpandRequest: () => openExpandedDialog(),
  });

  viewport.append(inlineCanvas.root, hudTop, statusPill);
  root.append(viewport, placesBar, infoBar);
  syncAll();

  function openExpandedDialog() {
    if (activeDialog?.dialog?.open) return;
    const dlgPlacesBar = el('div', { class: 'hk-pm-places', role: 'tablist', 'aria-label': '切换地点标点', hidden: card.places.length <= 1 });
    const dlgInfoBar = el('div', { class: 'hk-pm-info is-modal' });
    const dlgStatus = el('span', { class: 'hk-pm-modal-sub' }, card.subtitle || (card.places.length > 1 ? `共 ${card.places.length} 处地点 · 滚轮/双指缩放` : '可拖拽平移、滚轮或双指缩放'));

    const closeBtn = el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '关闭大地图', onclick: () => dlg.close() }, '关闭');
    const dlgHomeBtn = el('button', {
      type: 'button', class: 'hk-pm-btn', 'data-pm-act': 'home',
      onclick: () => homeBtn.click(),
    }, homeBtn.textContent);

    const dlgStyleBtn = el('button', {
      type: 'button', class: 'hk-pm-btn', 'data-pm-act': 'style',
      onclick: () => styleBtn.click(),
    }, styleBtn.textContent);

    const dlgStatusPill = el('div', { class: 'hk-pm-pill hk-pm-status', hidden: true });

    modalCanvas = createPlaceMapCanvas({
      places: card.places,
      selectedId,
      homeRef: activeHome(),
      showHome,
      initialZoom: card.zoom,
      interactiveWheel: true,
      initialStyle: inlineCanvas.getStyle(),
      onSelectPlace: (p) => selectPlace(p.id, false),
      onPickHome: handlePickedHome,
      onTileHealth: handleTileHealth,
    });
    if (pickingHome) modalCanvas.setPickHomeMode(true);

    const dlgTools = el('div', { class: 'hk-pm-hud hk-pm-hud-tr' },
      dlgStyleBtn,
      dlgHomeBtn,
      el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '放大一级', 'data-pm-act': 'zoom-in', onclick: () => modalCanvas?.zoomIn() }, '+'),
      el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '缩小一级', 'data-pm-act': 'zoom-out', onclick: () => modalCanvas?.zoomOut() }, '−'),
      el('button', { type: 'button', class: 'hk-pm-btn', 'aria-label': '复位视野', 'data-pm-act': 'fit', onclick: () => modalCanvas?.fitView({ includeHome: true, animate: true }) }, '复位'),
    );

    const dlgStageWrap = el('div', { class: 'hk-pm-modal-stage' },
      modalCanvas.root,
      el('div', { class: 'hk-pm-hud-top' }, el('span'), dlgTools),
      dlgStatusPill,
    );

    const dlg = el('dialog', { class: 'hk-pm-dialog', 'aria-label': `大地图：${card.title}` },
      el('div', { class: 'hk-pm-dialog-panel', onclick: (e) => e.stopPropagation() },
        el('header', { class: 'hk-pm-dialog-head' },
          el('div', { class: 'hk-pm-dialog-titles' }, el('strong', {}, card.title), dlgStatus),
          closeBtn),
        dlgStageWrap,
        dlgPlacesBar,
        dlgInfoBar),
    );
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
    dlg.addEventListener('close', () => {
      modalCanvas?.destroy();
      modalCanvas = null;
      activeDialog = null;
      dlg.remove();
      expandBtn.focus?.({ preventScroll: true });
    });

    activeDialog = {
      dialog: dlg,
      placesBar: dlgPlacesBar,
      infoBar: dlgInfoBar,
      home: dlgHomeBtn,
      style: dlgStyleBtn,
      statusPill: dlgStatusPill,
    };
    syncStyleLabel();
    syncHomeButton();
    syncStatusPill(true);
    document.body.appendChild(dlg);
    dlg.showModal();
    syncInfo();
    requestAnimationFrame(() => modalCanvas?.fitView({ includeHome: true, animate: false }));
  }

  const onHomeUpdate = (res) => {
    if (destroyed) return;
    ownerAllowed = res.ownerAllowed === true;
    homeRef = res.available ? { estimated: res.estimated, lat: res.lat, lon: res.lon } : null;
    if (homeRef) {
      tempHome = null;
      pickingHome = false;
      inlineCanvas.setPickHomeMode(false);
      modalCanvas?.setPickHomeMode(false);
      inlineCanvas.setHomeRef(homeRef, showHome, { refit: showHome });
      modalCanvas?.setHomeRef(homeRef, showHome, { refit: showHome });
    }
    syncAll();
  };
  if (card.showHome) {
    void fetchOwnerHomeRef().then((res) => {
      if (destroyed) return;
      if (res.ownerAllowed) homeListeners.add(onHomeUpdate);
      onHomeUpdate(res);
    });
  }

  return {
    root,
    openExpanded: openExpandedDialog,
    destroy() {
      destroyed = true;
      homeListeners.delete(onHomeUpdate);
      if (activeDialog?.dialog?.open) activeDialog.dialog.close();
      modalCanvas?.destroy();
      inlineCanvas.destroy();
    },
  };
}
