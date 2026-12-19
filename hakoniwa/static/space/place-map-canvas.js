// 箱庭通用地点地图画布（复用于主对话内联态、放大弹窗态与气泡对话）
import { el } from '../lib.js';
import {
  lonToWorldX,
  latToWorldY,
  worldXToLon,
  worldYToLat,
  metersPerPixel,
  niceScaleMeters,
  computeFitView,
  drawBasemapTiles,
  roundRectPath,
  haversineMeters,
} from './map-tiles.js';

const MIN_ZOOM = 3.5;
const MAX_ZOOM = 18.2;
const HOME_FIT_MAX_METERS = 20_000;

function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function resolveHostStyle() {
  return typeof document !== 'undefined' && document.documentElement?.dataset?.spaceAppearance === 'light'
    ? 'light'
    : 'dark';
}

function computePointsBounds(points) {
  let minLat = Infinity;
  let maxLat = -Infinity;
  let minLon = Infinity;
  let maxLon = -Infinity;
  for (const p of points) {
    if (!Number.isFinite(p?.lat) || !Number.isFinite(p?.lon)) continue;
    minLat = Math.min(minLat, p.lat);
    maxLat = Math.max(maxLat, p.lat);
    minLon = Math.min(minLon, p.lon);
    maxLon = Math.max(maxLon, p.lon);
  }
  if (!Number.isFinite(minLat)) return null;
  return { min_lat: minLat, max_lat: maxLat, min_lon: minLon, max_lon: maxLon };
}

export function createPlaceMapCanvas({
  places = [],
  selectedId = '',
  homeRef = null,
  showHome = true,
  initialZoom = null,
  interactiveWheel = false,
  initialStyle = 'auto',
  onSelectPlace = null,
  onPickHome = null,
  onTileHealth = null,
  onExpandRequest = null,
} = {}) {
  let currentSelectedId = selectedId || places[0]?.id || '';
  let currentHome = homeRef;
  let homeVisible = Boolean(showHome);
  let pickHomeMode = false;
  let userPickedStyle = initialStyle === 'light' || initialStyle === 'dark';
  let mapStyle = initialStyle === 'light' ? 'light' : (initialStyle === 'dark' ? 'dark' : resolveHostStyle());

  let centerLat = places[0]?.lat ?? 35.6812;
  let centerLon = places[0]?.lon ?? 139.7671;
  let zoom = Number.isFinite(initialZoom) ? Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Number(initialZoom))) : 15.8;
  let hasFitted = false;
  let destroyed = false;
  let drawRaf = 0;
  let animRaf = 0;
  let tilesDirty = true;
  let lastTileKey = '';
  let lastHealthSig = '';
  let hoveredId = '';
  const hitTargets = [];
  const registeredTiles = new Set();

  const stage = el('div', {
    class: `hk-pm-stage${mapStyle === 'light' ? ' is-light-tiles' : ''}${interactiveWheel ? ' is-modal-stage' : ''}`,
  });
  const tileCanvas = el('canvas', { class: 'hk-pm-tile-canvas', 'aria-hidden': 'true' });
  const canvas = el('canvas', {
    class: 'hk-pm-canvas',
    tabindex: '0',
    role: 'application',
    'aria-label': interactiveWheel
      ? '交互式地点地图（可拖拽平移、滚轮或双指缩放、方向键微调）'
      : '地点地图预览（可点击标点、按钮缩放或放大查看）',
  });
  const attrib = el('a', { class: 'hk-pm-attrib', href: 'https://www.openstreetmap.org/copyright',
    target: '_blank', rel: 'noopener noreferrer' }, '© OpenStreetMap');
  stage.append(tileCanvas, canvas, attrib);

  const onTileReady = () => {
    if (destroyed) return;
    tilesDirty = true;
    scheduleDraw();
  };

  function scheduleDraw() {
    if (destroyed || drawRaf) return;
    drawRaf = requestAnimationFrame(() => {
      drawRaf = 0;
      drawNow();
    });
  }

  function getSelectedPlace() {
    return places.find((p) => p.id === currentSelectedId) || places[0] || null;
  }

  function fitView({ includeHome = true, animate = false, forceHome = false } = {}) {
    const rect = stage.getBoundingClientRect();
    const w = Math.max(200, rect.width || (interactiveWheel ? 760 : 520));
    const h = Math.max(160, rect.height || (interactiveWheel ? 460 : 240));
    const pts = [...places];
    const primary = getSelectedPlace();
    if (includeHome && homeVisible && currentHome && Number.isFinite(currentHome.lat) && Number.isFinite(currentHome.lon)) {
      const dist = primary ? haversineMeters(currentHome.lat, currentHome.lon, primary.lat, primary.lon) : Infinity;
      if (forceHome || dist <= HOME_FIT_MAX_METERS) pts.push(currentHome);
    }
    const bounds = computePointsBounds(pts);
    const singleZ = Number.isFinite(initialZoom) ? Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Number(initialZoom))) : 16.0;
    const fit = computeFitView(bounds, w, h, interactiveWheel ? 78 : 62, {
      minZoom: MIN_ZOOM,
      maxZoom: 16.2,
      singleZoom: singleZ,
    });
    // 为顶部浮层胶囊留出约 14px 呼吸空间，避免最北侧标点贴近控制条
    const topBiasLat = worldYToLat(latToWorldY(fit.lat, fit.zoom) - (interactiveWheel ? 14 : 16), fit.zoom);
    const targetLat = pts.length > 1 ? topBiasLat : fit.lat;
    if (animate && !prefersReducedMotion()) {
      animateTo(targetLat, fit.lon, fit.zoom);
    } else {
      centerLat = targetLat;
      centerLon = fit.lon;
      zoom = fit.zoom;
      tilesDirty = true;
      scheduleDraw();
    }
  }

  function animateTo(tLat, tLon, tZoom) {
    if (animRaf) cancelAnimationFrame(animRaf);
    const clampedZ = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, tZoom));
    if (prefersReducedMotion()) {
      centerLat = tLat;
      centerLon = tLon;
      zoom = clampedZ;
      tilesDirty = true;
      scheduleDraw();
      return;
    }
    const sLat = centerLat;
    const sLon = centerLon;
    const sZoom = zoom;
    const t0 = performance.now();
    const dur = 280;
    const step = (now) => {
      if (destroyed) return;
      const p = Math.min(1, (now - t0) / dur);
      const ease = 1 - ((1 - p) ** 3);
      centerLat = sLat + (tLat - sLat) * ease;
      centerLon = sLon + (tLon - sLon) * ease;
      zoom = sZoom + (clampedZ - sZoom) * ease;
      drawNow();
      animRaf = p < 1 ? requestAnimationFrame(step) : 0;
    };
    animRaf = requestAnimationFrame(step);
  }

  function project(lat, lon, w, h, cWx, cWy) {
    return {
      x: lonToWorldX(lon, zoom) - cWx + w / 2,
      y: latToWorldY(lat, zoom) - cWy + h / 2,
    };
  }

  function drawPin(ctx, x, y, { active, hovered, indexLabel, isLight }) {
    const r = active ? 12.5 : (hovered ? 11.5 : 10);
    ctx.save();
    if (active || hovered) {
      ctx.fillStyle = active ? 'rgba(245, 184, 81, 0.28)' : 'rgba(245, 184, 81, 0.18)';
      ctx.beginPath();
      ctx.arc(x, y, r + 7, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.shadowColor = 'rgba(0, 0, 0, 0.28)';
    ctx.shadowBlur = 8;
    ctx.shadowOffsetY = 2;
    ctx.fillStyle = active ? '#f5b851' : (isLight ? '#1c1b19' : '#f4efe6');
    ctx.strokeStyle = active ? '#151311' : (isLight ? '#ffffff' : '#151311');
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.shadowColor = 'transparent';
    ctx.stroke();

    ctx.fillStyle = active ? '#151311' : (isLight ? '#ffffff' : '#151311');
    if (indexLabel) {
      ctx.font = '700 10.5px ui-monospace, SFMono-Regular, Menlo, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(indexLabel, x, y + 0.5);
    } else {
      ctx.beginPath();
      ctx.arc(x, y, 3.6, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
    return r;
  }

  function drawHomePin(ctx, x, y, isLight) {
    ctx.save();
    ctx.fillStyle = isLight ? 'rgba(15, 118, 110, 0.16)' : 'rgba(94, 234, 212, 0.20)';
    ctx.beginPath();
    ctx.arc(x, y, 17, 0, Math.PI * 2);
    ctx.fill();

    ctx.fillStyle = isLight ? '#0f766e' : '#5eead4';
    ctx.strokeStyle = isLight ? '#ffffff' : '#121110';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.arc(x, y, 10.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // 简洁屋顶图标（绝不展示地址或门牌）
    ctx.strokeStyle = isLight ? '#ffffff' : '#121110';
    ctx.lineWidth = 1.65;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(x - 4.4, y + 0.2);
    ctx.lineTo(x, y - 4.0);
    ctx.lineTo(x + 4.4, y + 0.2);
    ctx.moveTo(x - 2.9, y + 0.2);
    ctx.lineTo(x - 2.9, y + 3.8);
    ctx.lineTo(x + 2.9, y + 3.8);
    ctx.lineTo(x + 2.9, y + 0.2);
    ctx.stroke();
    ctx.restore();
  }

  function drawLabelPill(ctx, text, pt, radius, w, h, placedLabels, { emphasis, homeTone, isLight }) {
    ctx.save();
    ctx.font = '600 11.5px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    const shown = text.length > 18 ? `${text.slice(0, 17)}…` : text;
    const tw = Math.ceil(ctx.measureText(shown).width);
    const bw = tw + 16;
    const bh = 23;
    const candidates = [
      { x: pt.x + radius + 7, y: pt.y - bh / 2, w: bw, h: bh },
      { x: pt.x - bw / 2, y: pt.y - radius - bh - 7, w: bw, h: bh },
      { x: pt.x - radius - bw - 7, y: pt.y - bh / 2, w: bw, h: bh },
      { x: pt.x - bw / 2, y: pt.y + radius + 7, w: bw, h: bh },
    ];
    const fits = (b) => b.x > 8 && b.x + b.w < w - 8 && b.y > 38 && b.y + b.h < h - 26;
    const overlaps = (b) => placedLabels.some((o) => !(b.x + b.w < o.x || b.x > o.x + o.w || b.y + b.h < o.y || b.y > o.y + o.h));
    const box = candidates.find((c) => fits(c) && !overlaps(c))
      || (emphasis ? (candidates.find(fits) || candidates[0]) : null);
    if (!box) {
      ctx.restore();
      return;
    }
    placedLabels.push(box);
    if (homeTone) {
      ctx.fillStyle = isLight ? 'rgba(15, 118, 110, 0.94)' : 'rgba(20, 32, 30, 0.92)';
      ctx.strokeStyle = isLight ? 'rgba(255, 255, 255, 0.45)' : 'rgba(94, 234, 212, 0.45)';
    } else if (emphasis) {
      ctx.fillStyle = 'rgba(245, 184, 81, 0.96)';
      ctx.strokeStyle = 'rgba(18, 17, 16, 0.24)';
    } else {
      ctx.fillStyle = isLight ? 'rgba(255, 255, 255, 0.95)' : 'rgba(20, 19, 17, 0.86)';
      ctx.strokeStyle = isLight ? 'rgba(28, 27, 25, 0.12)' : 'rgba(255, 255, 255, 0.16)';
    }
    ctx.lineWidth = 1;
    roundRectPath(ctx, box.x, box.y, box.w, box.h, 11.5);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = homeTone
      ? (isLight ? '#ffffff' : '#99f6e4')
      : (emphasis ? '#151311' : (isLight ? '#1c1b19' : '#f4efe6'));
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(shown, box.x + 8, box.y + box.h / 2 + 0.5);
    ctx.restore();
  }

  function drawNow() {
    if (destroyed) return;
    const rect = stage.getBoundingClientRect();
    const w = Math.max(180, Math.round(rect.width || (interactiveWheel ? 760 : 520)));
    const h = Math.max(140, Math.round(rect.height || (interactiveWheel ? 460 : 240)));

    if (!hasFitted && rect.width > 40) {
      hasFitted = true;
      fitView({ includeHome: true, animate: false });
    }

    const dpr = Math.min(2.5, (typeof window !== 'undefined' && window.devicePixelRatio) || 1);
    const pxW = Math.round(w * dpr);
    const pxH = Math.round(h * dpr);
    if (tileCanvas.width !== pxW || tileCanvas.height !== pxH) {
      tileCanvas.width = pxW;
      tileCanvas.height = pxH;
      tilesDirty = true;
    }
    if (canvas.width !== pxW || canvas.height !== pxH) {
      canvas.width = pxW;
      canvas.height = pxH;
    }

    const tileKey = `${pxW}x${pxH}:${centerLat.toFixed(6)},${centerLon.toFixed(6)},${zoom.toFixed(4)}`;
    if (tilesDirty || tileKey !== lastTileKey) {
      const tCtx = tileCanvas.getContext('2d');
      if (tCtx) {
        tCtx.save();
        tCtx.scale(dpr, dpr);
        const health = drawBasemapTiles(tCtx, {
          w,
          h,
          centerLat,
          centerLon,
          zoom,
          onTileReady,
          registeredSet: registeredTiles,
          notifyOnError: true,
        });
        tCtx.restore();
        lastTileKey = tileKey;
        tilesDirty = false;
        const sig = `${health.ready}:${health.failed}:${health.pending}:${health.total}`;
        if (sig !== lastHealthSig && typeof onTileHealth === 'function') {
          lastHealthSig = sig;
          onTileHealth(health);
        }
      }
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const cWx = lonToWorldX(centerLon, zoom);
    const cWy = latToWorldY(centerLat, zoom);
    const isLight = mapStyle === 'light';
    const placedLabels = [];
    hitTargets.length = 0;

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    if (!isLight) {
      const grad = ctx.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.36, w / 2, h / 2, Math.max(w, h) * 0.8);
      grad.addColorStop(0, 'rgba(18, 17, 16, 0)');
      grad.addColorStop(1, 'rgba(18, 17, 16, 0.28)');
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, w, h);
    }

    const selected = getSelectedPlace();
    const hasHome = homeVisible && currentHome && Number.isFinite(currentHome.lat) && Number.isFinite(currentHome.lon);

    // 1. 家 → 目的地方向虚线与微箭头（直观看出步行方向与相对距离）
    if (hasHome && selected) {
      const hp = project(currentHome.lat, currentHome.lon, w, h, cWx, cWy);
      const dp = project(selected.lat, selected.lon, w, h, cWx, cWy);
      const distPx = Math.hypot(dp.x - hp.x, dp.y - hp.y);
      if (distPx > 22) {
        ctx.save();
        ctx.strokeStyle = isLight ? 'rgba(15, 118, 110, 0.72)' : 'rgba(94, 234, 212, 0.72)';
        ctx.lineWidth = 2.2;
        ctx.setLineDash([6, 6]);
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(hp.x, hp.y);
        ctx.lineTo(dp.x, dp.y);
        ctx.stroke();
        // 中点方向微箭头
        const mx = (hp.x + dp.x) / 2;
        const my = (hp.y + dp.y) / 2;
        const angle = Math.atan2(dp.y - hp.y, dp.x - hp.x);
        ctx.setLineDash([]);
        ctx.translate(mx, my);
        ctx.rotate(angle);
        ctx.fillStyle = isLight ? '#0f766e' : '#5eead4';
        ctx.beginPath();
        ctx.moveTo(5.5, 0);
        ctx.lineTo(-4.5, -4.2);
        ctx.lineTo(-2.5, 0);
        ctx.lineTo(-4.5, 4.2);
        ctx.closePath();
        ctx.fill();
        ctx.restore();
      }
      if (hp.x > -24 && hp.x < w + 24 && hp.y > -24 && hp.y < h + 24) {
        drawHomePin(ctx, hp.x, hp.y, isLight);
        drawLabelPill(ctx, currentHome.estimated ? '家附近' : '家', hp, 11, w, h, placedLabels, { emphasis: true, homeTone: true, isLight });
      }
    }

    // 2. 目的地标点（未选中先画，当前选中顶层高亮）
    const ordered = places
      .map((p, idx) => ({ p, idx }))
      .sort((a, b) => Number(a.p.id === currentSelectedId) - Number(b.p.id === currentSelectedId));
    const multi = places.length > 1;
    for (const { p, idx } of ordered) {
      const pt = project(p.lat, p.lon, w, h, cWx, cWy);
      if (pt.x < -30 || pt.x > w + 30 || pt.y < -30 || pt.y > h + 30) continue;
      const active = p.id === currentSelectedId;
      const hovered = p.id === hoveredId;
      const r = drawPin(ctx, pt.x, pt.y, {
        active,
        hovered,
        indexLabel: multi ? String(idx + 1) : '',
        isLight,
      });
      hitTargets.push({ id: p.id, place: p, x: pt.x, y: pt.y, r: r + 8 });
      drawLabelPill(ctx, p.name, pt, r, w, h, placedLabels, { emphasis: active || hovered, homeTone: false, isLight });
    }

    // 3. 左下比例尺
    const mpp = metersPerPixel(centerLat, zoom);
    const scaleM = niceScaleMeters(mpp * 68);
    const barPx = Math.max(28, Math.min(110, scaleM / mpp));
    const scaleText = scaleM >= 1000 ? `${scaleM / 1000} km` : `${scaleM} m`;
    const bx = 12;
    const by = h - 12;
    ctx.save();
    ctx.strokeStyle = isLight ? 'rgba(28, 27, 25, 0.56)' : 'rgba(244, 239, 230, 0.56)';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(bx, by - 4);
    ctx.lineTo(bx, by);
    ctx.lineTo(bx + barPx, by);
    ctx.lineTo(bx + barPx, by - 4);
    ctx.stroke();
    ctx.fillStyle = isLight ? 'rgba(28, 27, 25, 0.72)' : 'rgba(244, 239, 230, 0.72)';
    ctx.font = '600 10px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    ctx.fillText(scaleText, bx + 4, by - 3);
    ctx.restore();

    ctx.restore();
  }

  // 指针拖拽 / 双指缩放 / 点击选标点或点选家位置
  const pointers = new Map();
  let dragStart = null;
  let moved = 0;
  let pinchDist = 0;
  let pinchZoom = zoom;
  let multiTouchActive = false;

  const makeDragStart = (pt) => ({
    x: pt.x,
    y: pt.y,
    wx: lonToWorldX(centerLon, zoom),
    wy: latToWorldY(centerLat, zoom),
    zoom,
  });

  const startPinch = () => {
    const pts = [...pointers.values()];
    if (pts.length >= 2) {
      pinchDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
      pinchZoom = zoom;
    } else {
      pinchDist = 0;
    }
  };

  const reconcilePointers = () => {
    if (pointers.size === 0) {
      dragStart = null;
      pinchDist = 0;
      multiTouchActive = false;
    } else if (pointers.size === 1) {
      pinchDist = 0;
      const [rem] = pointers.values();
      dragStart = makeDragStart(rem);
    } else {
      dragStart = null;
      startPinch();
    }
  };

  const pickTarget = (lx, ly) => {
    for (let i = hitTargets.length - 1; i >= 0; i -= 1) {
      const t = hitTargets[i];
      if (Math.hypot(lx - t.x, ly - t.y) <= t.r) return t;
    }
    return null;
  };

  canvas.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 && ev.pointerType === 'mouse') return;
    if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
    try { canvas.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (pointers.size === 1) {
      multiTouchActive = false;
      dragStart = makeDragStart({ x: ev.clientX, y: ev.clientY });
      moved = 0;
    } else {
      multiTouchActive = true;
      dragStart = null;
      moved = 99;
      startPinch();
    }
  });

  canvas.addEventListener('pointermove', (ev) => {
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;
    if (pointers.has(ev.pointerId)) {
      pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (pointers.size >= 2) {
        if (pinchDist > 12) {
          const pts = [...pointers.values()];
          const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
          if (dist > 12) {
            zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, pinchZoom + Math.log2(dist / pinchDist)));
            moved = 99;
            scheduleDraw();
          }
        }
        return;
      }
      if (dragStart && pointers.size === 1) {
        if (dragStart.zoom !== zoom) {
          dragStart = makeDragStart({ x: ev.clientX, y: ev.clientY });
          return;
        }
        const dx = ev.clientX - dragStart.x;
        const dy = ev.clientY - dragStart.y;
        moved = Math.max(moved, Math.hypot(dx, dy));
        if (moved > 3) {
          centerLon = worldXToLon(dragStart.wx - dx, zoom);
          centerLat = worldYToLat(dragStart.wy - dy, zoom);
          scheduleDraw();
        }
        return;
      }
    }
    if (pickHomeMode) {
      canvas.style.cursor = 'crosshair';
      return;
    }
    const hit = pickTarget(lx, ly);
    const nextHover = hit?.id || '';
    if (nextHover !== hoveredId) {
      hoveredId = nextHover;
      canvas.style.cursor = hit ? 'pointer' : 'grab';
      scheduleDraw();
    }
  });

  const endPointer = (ev) => {
    if (!pointers.has(ev.pointerId)) return;
    const wasTap = pointers.size === 1 && !multiTouchActive && moved < 6;
    pointers.delete(ev.pointerId);
    reconcilePointers();
    if (!wasTap) return;
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;
    if (pickHomeMode && typeof onPickHome === 'function') {
      const cWx = lonToWorldX(centerLon, zoom);
      const cWy = latToWorldY(centerLat, zoom);
      const pickedLat = Math.max(-85, Math.min(85, worldYToLat(cWy + (ly - rect.height / 2), zoom)));
      const pickedLon = Math.max(-180, Math.min(180, worldXToLon(cWx + (lx - rect.width / 2), zoom)));
      pickHomeMode = false;
      canvas.style.cursor = 'grab';
      onPickHome({ label: '家', lat: Number(pickedLat.toFixed(6)), lon: Number(pickedLon.toFixed(6)) });
      return;
    }
    const hit = pickTarget(lx, ly);
    if (hit) {
      currentSelectedId = hit.id;
      animateTo(hit.place.lat, hit.place.lon, Math.max(zoom, 15.8));
      onSelectPlace?.(hit.place);
    } else if (!interactiveWheel && ev.pointerType === 'touch' && typeof onExpandRequest === 'function') {
      onExpandRequest();
    }
  };
  canvas.addEventListener('pointerup', endPointer);
  canvas.addEventListener('pointercancel', (ev) => {
    if (!pointers.has(ev.pointerId)) return;
    pointers.delete(ev.pointerId);
    reconcilePointers();
  });
  canvas.addEventListener('pointerleave', () => {
    if (!pointers.size && hoveredId) { hoveredId = ''; scheduleDraw(); }
  });

  canvas.addEventListener('dblclick', (ev) => {
    ev.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;
    const nextZ = Math.min(MAX_ZOOM, zoom + 1.0);
    const ptLon = worldXToLon(lonToWorldX(centerLon, zoom) + (lx - rect.width / 2), zoom);
    const ptLat = worldYToLat(latToWorldY(centerLat, zoom) + (ly - rect.height / 2), zoom);
    const nextWx = lonToWorldX(ptLon, nextZ) - (lx - rect.width / 2);
    const nextWy = latToWorldY(ptLat, nextZ) - (ly - rect.height / 2);
    animateTo(worldYToLat(nextWy, nextZ), worldXToLon(nextWx, nextZ), nextZ);
  });

  canvas.addEventListener('wheel', (ev) => {
    // 内联态不劫持聊天页面垂直滚屏；弹窗放大态或按住 Shift 时启用以光标为中心的平滑缩放
    if (!interactiveWheel && !ev.shiftKey) return;
    if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey || Math.abs(ev.deltaX) >= Math.abs(ev.deltaY)) return;
    ev.preventDefault();
    if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;
    const delta = -ev.deltaY * (ev.deltaMode === 1 ? 0.06 : 0.0022);
    const nextZ = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom + delta));
    if (Math.abs(nextZ - zoom) < 1e-4) return;
    const cLon = worldXToLon(lonToWorldX(centerLon, zoom) + (lx - rect.width / 2), zoom);
    const cLat = worldYToLat(latToWorldY(centerLat, zoom) + (ly - rect.height / 2), zoom);
    zoom = nextZ;
    centerLon = worldXToLon(lonToWorldX(cLon, nextZ) - (lx - rect.width / 2), nextZ);
    centerLat = worldYToLat(latToWorldY(cLat, nextZ) - (ly - rect.height / 2), nextZ);
    scheduleDraw();
  }, { passive: false });

  canvas.addEventListener('keydown', (ev) => {
    if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey || ev.isComposing || ev.keyCode === 229) return;
    const stepPx = 44;
    if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); animateTo(centerLat, centerLon, zoom + 0.8); }
    else if (ev.key === '-' || ev.key === '_') { ev.preventDefault(); animateTo(centerLat, centerLon, zoom - 0.8); }
    else if (ev.key === '0') { ev.preventDefault(); fitView({ includeHome: true, animate: true }); }
    else if (ev.key === 'ArrowLeft') { ev.preventDefault(); centerLon = worldXToLon(lonToWorldX(centerLon, zoom) - stepPx, zoom); scheduleDraw(); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); centerLon = worldXToLon(lonToWorldX(centerLon, zoom) + stepPx, zoom); scheduleDraw(); }
    else if (ev.key === 'ArrowUp') { ev.preventDefault(); centerLat = worldYToLat(latToWorldY(centerLat, zoom) - stepPx, zoom); scheduleDraw(); }
    else if (ev.key === 'ArrowDown') { ev.preventDefault(); centerLat = worldYToLat(latToWorldY(centerLat, zoom) + stepPx, zoom); scheduleDraw(); }
  });

  let ro = null;
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(() => scheduleDraw());
    ro.observe(stage);
  }

  const onAppearance = () => {
    if (!userPickedStyle && !destroyed) setStyle(resolveHostStyle(), false);
  };
  if (typeof window !== 'undefined') window.addEventListener('hk-space-appearance-change', onAppearance);

  function setStyle(next, manual = true) {
    if (manual) userPickedStyle = true;
    mapStyle = next === 'light' ? 'light' : 'dark';
    stage.classList.toggle('is-light-tiles', mapStyle === 'light');
    tilesDirty = true;
    scheduleDraw();
  }

  requestAnimationFrame(drawNow);

  return {
    root: stage,
    getStyle: () => mapStyle,
    setStyle,
    zoomIn: () => animateTo(centerLat, centerLon, zoom + 0.9),
    zoomOut: () => animateTo(centerLat, centerLon, zoom - 0.9),
    fitView,
    selectPlace(id, { fly = true } = {}) {
      currentSelectedId = id;
      const hit = places.find((p) => p.id === id);
      if (hit && fly) animateTo(hit.lat, hit.lon, Math.max(zoom, 15.8));
      else scheduleDraw();
    },
    setHomeRef(ref, visible = homeVisible, { refit = false } = {}) {
      currentHome = ref;
      homeVisible = Boolean(visible);
      if (refit) fitView({ includeHome: true, animate: true });
      else scheduleDraw();
    },
    setPickHomeMode(on) {
      pickHomeMode = Boolean(on);
      canvas.style.cursor = pickHomeMode ? 'crosshair' : 'grab';
      stage.classList.toggle('is-picking-home', pickHomeMode);
    },
    reloadTiles() {
      tilesDirty = true;
      lastTileKey = '';
      lastHealthSig = '';
      scheduleDraw();
    },
    destroy() {
      destroyed = true;
      if (typeof window !== 'undefined') window.removeEventListener('hk-space-appearance-change', onAppearance);
      if (animRaf) cancelAnimationFrame(animRaf);
      if (drawRaf) cancelAnimationFrame(drawRaf);
      if (ro) ro.disconnect();
      for (const entry of registeredTiles) {
        entry.waiters?.delete(onTileReady);
        entry.errorWaiters?.delete(onTileReady);
      }
      registeredTiles.clear();
    },
  };
}
