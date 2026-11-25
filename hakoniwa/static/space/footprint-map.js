// 箱庭「复盘 · 足迹轨迹」零依赖 Web Mercator (EPSG:3857) 瓦片 + HiDPI 矢量轨迹地图引擎
// 1. 支持 @2x 街道瓦片（暗色暖黑 / 浅色纸面，referrerPolicy='no-referrer' 不泄来源）与离线经纬网格兜底；
// 2. 分段着色渲染（步行薄荷绿、乘车琥珀金、地铁/室内断信号弧形虚线）+ 行进方向微箭头；
// 3. 停留点编号锚点（避让防重叠标签）、录音场次信标（点击直跳录音复盘）、照片簇锚点；
// 4. 连续缩放平移、停留点平滑聚焦飞入，以及底部时间轴回放彗星（尊重 prefers-reduced-motion）。

import { el } from '../lib.js';

const TILE_SIZE = 256;
const MIN_ZOOM = 9.5;
const MAX_ZOOM = 18.2;

// 全局内存瓦片缓存（跨切换保留已解码 Image，避免切 Tab 闪烁）
const TILE_CACHE = new Map();
const MAX_CACHE_TILES = 240;

function lonToWorldX(lon, zoom) {
  return ((lon + 180) / 360) * TILE_SIZE * (2 ** zoom);
}

function latToWorldY(lat, zoom) {
  const clamped = Math.max(-85.051128, Math.min(85.051128, lat));
  const sin = Math.sin((clamped * Math.PI) / 180);
  return (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * TILE_SIZE * (2 ** zoom);
}

function worldXToLon(wx, zoom) {
  return (wx / (TILE_SIZE * (2 ** zoom))) * 360 - 180;
}

function worldYToLat(wy, zoom) {
  const n = Math.PI - (2 * Math.PI * wy) / (TILE_SIZE * (2 ** zoom));
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

function metersPerPixel(lat, zoom) {
  return (156543.03392 * Math.cos((lat * Math.PI) / 180)) / (2 ** zoom);
}

function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function getTileEntry(z, x, y, onReady, registeredSet) {
  const maxIdx = 2 ** z;
  const wrappedX = ((x % maxIdx) + maxIdx) % maxIdx;
  if (y < 0 || y >= maxIdx) return null;
  const key = `osm:${z}:${wrappedX}:${y}`;
  const existing = TILE_CACHE.get(key);
  if (existing) {
    if (existing.status === 'pending' && onReady) {
      existing.waiters.add(onReady);
      if (registeredSet) registeredSet.add(existing);
    }
    return existing;
  }
  if (TILE_CACHE.size >= MAX_CACHE_TILES) {
    const oldestKey = TILE_CACHE.keys().next().value;
    if (oldestKey) TILE_CACHE.delete(oldestKey);
  }
  const url = `https://tile.openstreetmap.org/${z}/${wrappedX}/${y}.png`;
  const entry = { status: 'pending', img: null, waiters: new Set() };
  if (onReady) {
    entry.waiters.add(onReady);
    if (registeredSet) registeredSet.add(entry);
  }
  TILE_CACHE.set(key, entry);

  if (typeof Image !== 'undefined') {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.referrerPolicy = 'no-referrer';
    img.decoding = 'async';
    img.onload = () => {
      entry.status = 'ready';
      entry.img = img;
      const list = [...entry.waiters];
      entry.waiters.clear();
      list.forEach((fn) => { try { fn(); } catch { /* ignore */ } });
    };
    img.onerror = () => {
      entry.status = 'error';
      entry.waiters.clear();
    };
    img.src = url;
  }
  return entry;
}

function hitKey(hit) {
  if (!hit) return '';
  if (hit.kind === 'stop') return `stop:${hit.stopIndex}`;
  if (hit.kind === 'session') return `session:${hit.sessionId}`;
  if (hit.kind === 'trail') return `trail:${hit.date}`;
  if (hit.kind === 'photo') return `photo:${hit.tip}`;
  return `${hit.kind}:${hit.x}:${hit.y}`;
}

function computeFitView(bounds, width, height, padding = 54) {
  if (!bounds || !Number.isFinite(bounds.min_lat) || !Number.isFinite(bounds.max_lat)) {
    return { lat: 35.706, lon: 139.708, zoom: 14.2 };
  }
  const minLat = bounds.min_lat;
  const maxLat = bounds.max_lat;
  const minLon = bounds.min_lon;
  const maxLon = bounds.max_lon;
  const centerLat = (minLat + maxLat) / 2;
  const centerLon = (minLon + maxLon) / 2;

  const latSpan = Math.abs(maxLat - minLat);
  const lonSpan = Math.abs(maxLon - minLon);
  if (latSpan < 0.0005 && lonSpan < 0.0005) {
    return { lat: centerLat, lon: centerLon, zoom: 16.0 };
  }

  const availW = Math.max(120, width - padding * 2);
  const availH = Math.max(100, height - padding * 2);
  const wx0 = lonToWorldX(minLon, 0);
  const wx1 = lonToWorldX(maxLon, 0);
  const wy0 = latToWorldY(maxLat, 0);
  const wy1 = latToWorldY(minLat, 0);

  const zx = Math.log2(availW / Math.max(1e-6, Math.abs(wx1 - wx0)));
  const zy = Math.log2(availH / Math.max(1e-6, Math.abs(wy1 - wy0)));
  const zoom = Math.max(MIN_ZOOM, Math.min(16.6, Math.min(zx, zy)));
  return { lat: centerLat, lon: centerLon, zoom };
}

function roundRectPath(ctx, x, y, w, h, r) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

function niceScaleMeters(rawMeters) {
  const steps = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
  for (const s of steps) {
    if (s >= rawMeters) return s;
  }
  return 50000;
}

function speedToColor(kmh, isLight) {
  const v = Math.max(0, Math.min(45, Number(kmh) || 0));
  const lerp = (a, b, t) => Math.round(a + (b - a) * t);
  const c0 = isLight ? [22, 163, 74] : [74, 222, 128];   // 慢：绿
  const c1 = isLight ? [217, 119, 6] : [245, 184, 81];   // 中：琥珀
  const c2 = isLight ? [220, 38, 38] : [248, 113, 113];  // 快：红
  if (v <= 15) {
    const t = v / 15;
    return `rgb(${lerp(c0[0], c1[0], t)}, ${lerp(c0[1], c1[1], t)}, ${lerp(c0[2], c1[2], t)})`;
  }
  const t = (v - 15) / 30;
  return `rgb(${lerp(c1[0], c2[0], t)}, ${lerp(c1[1], c2[1], t)}, ${lerp(c1[2], c2[2], t)})`;
}

export function createFootprintMap({
  dayData = {},
  overlayData = null,
  compact = false,
  initialMapStyle = 'dark',
  activeStopIndex = null,
  onSelectStop = null,
  onSelectSession = null,
  onSelectDate = null,
  onExpandMap = null,
  overlaySpan = 1,
  onChangeOverlaySpan = null,
} = {}) {
  let mapStyle = initialMapStyle === 'light' ? 'light' : 'dark';
  let colorMode = 'mode'; // 'mode'（步行/乘车） | 'speed'（慢绿→快红渐变）
  let legendEl = null;
  const renderLegend = () => {
    if (!legendEl) return;
    legendEl.textContent = '';
    if (colorMode === 'speed') {
      legendEl.appendChild(el('span', { class: 'sp-fp-leg-item' }, '慢'));
      legendEl.appendChild(el('span', {
        style: 'display:inline-block;width:54px;height:6px;border-radius:99px;vertical-align:middle;margin:0 4px;background:linear-gradient(90deg,#22c55e,#f59e0b,#ef4444);',
        'aria-hidden': 'true',
      }));
      legendEl.appendChild(el('span', { class: 'sp-fp-leg-item' }, '快'));
    } else {
      legendEl.appendChild(el('span', { class: 'sp-fp-leg-item is-walk' }, '步行'));
      legendEl.appendChild(el('span', { class: 'sp-fp-leg-item is-transit' }, '乘车'));
      legendEl.appendChild(el('span', { class: 'sp-fp-leg-item is-gap' }, '地下/断续'));
    }
  };
  let centerLat = dayData?.bounds?.center_lat ?? 35.7065;
  let centerLon = dayData?.bounds?.center_lon ?? 139.7065;
  let zoom = compact ? 14.0 : 14.6;
  let selectedStopIdx = activeStopIndex;
  let hoveredHit = null;
  let hasFittedOnce = false;
  let destroyed = false;
  let animRaf = 0;
  let drawRaf = 0;
  let lastTileViewKey = '';
  let tilesDirty = true;
  const registeredTileEntries = new Set();
  const onTileReady = () => {
    if (destroyed) return;
    tilesDirty = true;
    scheduleDraw();
  };

  // 回放状态
  const replayPts = Array.isArray(dayData?.replay_points) ? dayData.replay_points : [];
  let replayPlaying = false;
  let replayRaf = 0;
  let replayProgress = 1.0; // 1.0 表示展示完整全天轨迹
  let lastFrameTs = 0;

  const hitTargets = [];

  const stage = el('div', {
    class: `sp-fp-map-stage${compact ? ' is-compact' : ''}${mapStyle === 'light' ? ' is-light-tiles' : ''}`,
  });

  // 底层独立街道瓦片画布（通过硬件加速 CSS filter 切换暖黑暗底 / 浅色纸面街景，不污染上层荧光轨迹与标注色相）
  const tileCanvas = el('canvas', {
    class: 'sp-fp-tile-canvas',
    'aria-hidden': 'true',
  });
  stage.appendChild(tileCanvas);

  const canvas = el('canvas', {
    class: 'sp-fp-map-canvas',
    tabindex: compact ? '-1' : '0',
    role: 'application',
    'aria-label': compact
      ? `${dayData?.distance_display || ''} 当日轨迹缩略地图`
      : '当日 GPS 运动轨迹交互地图（可拖拽平移、滚轮缩放、方向键微调）',
  });
  stage.appendChild(canvas);

  const hoverTip = el('div', { class: 'sp-fp-hover-tip', hidden: true });
  stage.appendChild(hoverTip);

  // 顶部栏：左右弹性分布，窄屏自动折行零遮挡
  const topBar = el('div', { class: 'sp-fp-hud-top' });

  const statCoreParts = [];
  if (dayData?.moving_minutes > 0) statCoreParts.push(`移动 ${dayData.moving_minutes}m`);
  if (dayData?.stop_count > 0) statCoreParts.push(`${dayData.stop_count} 处停留`);
  const statExtraParts = [];
  if (!compact && dayData?.walking_m > 0) statExtraParts.push(`步行 ${dayData.walking_display}`);
  if (!compact && dayData?.transit_m > 0) statExtraParts.push(`乘车 ${dayData.transit_display}`);

  const topLeftHud = el('div', { class: 'sp-fp-hud sp-fp-hud-tl' },
    el('span', { class: 'sp-fp-hud-dist num' }, dayData?.distance_display || '0 m'),
    statCoreParts.length
      ? el('span', { class: 'sp-fp-hud-sub num' }, statCoreParts.join(' · '))
      : null,
    statExtraParts.length
      ? el('span', { class: 'sp-fp-hud-sub sp-fp-hud-extra num' }, `· ${statExtraParts.join(' · ')}`)
      : null,
  );
  topBar.appendChild(topLeftHud);

  // 顶部右侧：紧凑模式放「展开大地图」，完整模式放「单日/7日/14日 + 底图切换 + 缩放复位」
  if (compact) {
    if (typeof onExpandMap === 'function') {
      const expandBtn = el('button', {
        type: 'button',
        class: 'sp-fp-pill-btn sp-fp-hud sp-fp-hud-tr',
        'data-fp-expand': '1',
        onclick: () => onExpandMap(),
      }, '展开足迹地图 →');
      topBar.appendChild(expandBtn);
    }
  } else {
    const spanGroup = el('div', { class: 'sp-fp-seg-group', role: 'group', 'aria-label': '轨迹时间跨度叠印' },
      ...[
        { span: 1, label: '单日' },
        { span: 7, label: '近 7 日' },
        { span: 14, label: '近 14 日' },
      ].map((opt) => el('button', {
        type: 'button',
        class: `sp-fp-seg-btn${Number(overlaySpan) === opt.span ? ' is-active' : ''}`,
        'aria-pressed': Number(overlaySpan) === opt.span ? 'true' : 'false',
        'data-fp-span': String(opt.span),
        onclick: () => {
          if (typeof onChangeOverlaySpan === 'function' && Number(overlaySpan) !== opt.span) {
            onChangeOverlaySpan(opt.span);
          }
        },
      }, opt.label)),
    );

    const colorBtn = el('button', {
      type: 'button',
      class: 'sp-fp-icon-btn',
      'aria-label': '切换速度渐变色轨迹',
      'data-fp-color-toggle': '1',
      onclick: () => {
        colorMode = colorMode === 'mode' ? 'speed' : 'mode';
        colorBtn.textContent = colorMode === 'mode' ? '速度色' : '交通色';
        colorBtn.setAttribute('aria-label', colorMode === 'mode' ? '切换速度渐变色轨迹' : '切换交通方式配色');
        renderLegend();
        scheduleDraw();
      },
    }, '速度色');

    const styleBtn = el('button', {
      type: 'button',
      class: 'sp-fp-icon-btn',
      'aria-label': mapStyle === 'dark' ? '切换浅色街景底图' : '切换暗色底图',
      'data-fp-style-toggle': '1',
      onclick: () => {
        mapStyle = mapStyle === 'dark' ? 'light' : 'dark';
        stage.classList.toggle('is-light-tiles', mapStyle === 'light');
        styleBtn.textContent = mapStyle === 'dark' ? '街景' : '暗底';
        styleBtn.setAttribute('aria-label', mapStyle === 'dark' ? '切换浅色街景底图' : '切换暗色底图');
        tilesDirty = true;
        scheduleDraw();
      },
    }, mapStyle === 'dark' ? '街景' : '暗底');

    const zoomTools = el('div', { class: 'sp-fp-zoom-group' },
      colorBtn,
      styleBtn,
      el('button', {
        type: 'button',
        class: 'sp-fp-icon-btn',
        'aria-label': '放大地图',
        'data-fp-zoom': 'in',
        onclick: () => animateTo(centerLat, centerLon, Math.min(MAX_ZOOM, zoom + 0.85)),
      }, '+'),
      el('button', {
        type: 'button',
        class: 'sp-fp-icon-btn',
        'aria-label': '缩小地图',
        'data-fp-zoom': 'out',
        onclick: () => animateTo(centerLat, centerLon, Math.max(MIN_ZOOM, zoom - 0.85)),
      }, '−'),
      el('button', {
        type: 'button',
        class: 'sp-fp-icon-btn',
        'aria-label': '复位全局轨迹视野',
        'data-fp-fit': '1',
        onclick: () => fitActiveBounds(true),
      }, '复位'),
    );

    topBar.appendChild(el('div', { class: 'sp-fp-hud sp-fp-hud-tr' }, spanGroup, zoomTools));
  }
  stage.appendChild(topBar);

  // 底部回放控制胶囊（仅在完整模式且有 >=2 个轨迹采样点时挂载）
  let playBtn = null;
  let scrubInput = null;
  let scrubReadout = null;
  if (!compact && replayPts.length >= 2) {
    const startLbl = replayPts[0].time || dayData?.start_time || '';
    const endLbl = replayPts[replayPts.length - 1].time || dayData?.end_time || '';
    scrubReadout = el('span', { class: 'sp-fp-scrub-time num' }, `${startLbl} – ${endLbl}`);

    playBtn = el('button', {
      type: 'button',
      class: 'sp-fp-play-btn',
      'aria-pressed': 'false',
      'data-fp-play': '1',
      onclick: () => toggleReplay(),
    }, '▶ 回放');

    scrubInput = el('input', {
      type: 'range',
      class: 'sp-fp-scrub-slider',
      min: '0',
      max: '1000',
      value: '1000',
      'aria-label': '按时间拖动回放当日轨迹进度',
      oninput: (ev) => {
        stopReplayLoop();
        replayProgress = Math.max(0, Math.min(1, Number(ev.currentTarget.value) / 1000));
        updateScrubReadout();
        scheduleDraw();
      },
    });

    legendEl = el('div', { class: 'sp-fp-legend' });
    renderLegend();

    stage.appendChild(el('div', { class: 'sp-fp-hud sp-fp-hud-bottom' },
      playBtn,
      scrubInput,
      scrubReadout,
      legendEl,
    ));
  } else if (!compact) {
    legendEl = el('div', { class: 'sp-fp-legend' });
    renderLegend();
    stage.appendChild(el('div', { class: 'sp-fp-hud sp-fp-hud-bottom is-legend-only' },
      legendEl,
    ));
  }

  stage.appendChild(el('div', { class: 'sp-fp-attrib', 'aria-hidden': 'true' }, '© OpenStreetMap'));

  function getTargetBounds() {
    if (Number(overlaySpan) > 1 && overlayData?.bounds) return overlayData.bounds;
    return dayData?.bounds || overlayData?.bounds || null;
  }

  function fitActiveBounds(animate = false) {
    const rect = stage.getBoundingClientRect();
    const w = rect.width || (compact ? 520 : 820);
    const h = rect.height || (compact ? 210 : 540);
    const next = computeFitView(getTargetBounds(), w, h, compact ? 32 : 58);
    selectedStopIdx = null;
    if (animate && !prefersReducedMotion()) {
      animateTo(next.lat, next.lon, next.zoom);
    } else {
      centerLat = next.lat;
      centerLon = next.lon;
      zoom = next.zoom;
      scheduleDraw();
    }
  }

  function animateTo(targetLat, targetLon, targetZoom) {
    if (animRaf) cancelAnimationFrame(animRaf);
    if (prefersReducedMotion()) {
      centerLat = targetLat;
      centerLon = targetLon;
      zoom = targetZoom;
      scheduleDraw();
      return;
    }
    const sLat = centerLat;
    const sLon = centerLon;
    const sZoom = zoom;
    const startTs = performance.now();
    const dur = 320;
    const step = (now) => {
      if (destroyed) return;
      const p = Math.min(1, (now - startTs) / dur);
      const ease = 1 - ((1 - p) ** 3);
      centerLat = sLat + (targetLat - sLat) * ease;
      centerLon = sLon + (targetLon - sLon) * ease;
      zoom = sZoom + (targetZoom - sZoom) * ease;
      drawNow();
      if (p < 1) {
        animRaf = requestAnimationFrame(step);
      } else {
        animRaf = 0;
      }
    };
    animRaf = requestAnimationFrame(step);
  }

  function currentCometSample() {
    if (replayPts.length < 2) return null;
    const t0 = replayPts[0].t;
    const t1 = replayPts[replayPts.length - 1].t;
    if (t1 <= t0) return { ...replayPts[replayPts.length - 1], epoch: t1 };
    const curEpoch = t0 + (t1 - t0) * replayProgress;
    for (let i = 0; i < replayPts.length - 1; i += 1) {
      const a = replayPts[i];
      const b = replayPts[i + 1];
      if (curEpoch >= a.t && curEpoch <= b.t) {
        const span = Math.max(1, b.t - a.t);
        const r = (curEpoch - a.t) / span;
        return {
          lat: a.lat + (b.lat - a.lat) * r,
          lon: a.lon + (b.lon - a.lon) * r,
          time: r < 0.5 ? a.time : b.time,
          speed_kmh: Number((a.speed_kmh + (b.speed_kmh - a.speed_kmh) * r).toFixed(1)),
          mode: b.mode || a.mode,
          epoch: curEpoch,
        };
      }
    }
    const last = replayPts[replayPts.length - 1];
    return { ...last, epoch: curEpoch };
  }

  function updateScrubReadout() {
    if (!scrubReadout || replayPts.length < 2) return;
    if (replayProgress >= 0.999 && !replayPlaying) {
      const s0 = replayPts[0].time || '';
      const s1 = replayPts[replayPts.length - 1].time || '';
      scrubReadout.textContent = `${s0} – ${s1}`;
      return;
    }
    const sample = currentCometSample();
    if (!sample) return;
    const modeWord = sample.mode === 'transit' ? '乘车' : (sample.mode === 'cycling' ? '骑行' : '步行');
    const spdStr = sample.speed_kmh >= 0.6 ? ` · ${sample.speed_kmh.toFixed(1)} km/h` : '';
    scrubReadout.textContent = `${sample.time} · ${modeWord}${spdStr}`;
  }

  function stopReplayLoop() {
    replayPlaying = false;
    if (replayRaf) {
      cancelAnimationFrame(replayRaf);
      replayRaf = 0;
    }
    if (playBtn) {
      playBtn.textContent = '▶ 回放';
      playBtn.setAttribute('aria-pressed', 'false');
    }
  }

  function toggleReplay() {
    if (replayPlaying) {
      stopReplayLoop();
      updateScrubReadout();
      scheduleDraw();
      return;
    }
    if (prefersReducedMotion()) {
      replayProgress = replayProgress >= 0.98 ? 0.5 : 1.0;
      if (scrubInput) scrubInput.value = String(Math.round(replayProgress * 1000));
      updateScrubReadout();
      scheduleDraw();
      return;
    }
    if (replayProgress >= 0.995) replayProgress = 0;
    replayPlaying = true;
    lastFrameTs = performance.now();
    if (playBtn) {
      playBtn.textContent = '⏸ 暂停';
      playBtn.setAttribute('aria-pressed', 'true');
    }
    const tick = (now) => {
      if (destroyed || !replayPlaying) return;
      const dt = Math.min(64, Math.max(0, now - lastFrameTs));
      lastFrameTs = now;
      // 14 秒完整走完一整天轨迹
      replayProgress = Math.min(1, replayProgress + dt / 14000);
      if (scrubInput) scrubInput.value = String(Math.round(replayProgress * 1000));
      updateScrubReadout();
      drawNow();
      if (replayProgress < 1) {
        replayRaf = requestAnimationFrame(tick);
      } else {
        stopReplayLoop();
        updateScrubReadout();
        scheduleDraw();
      }
    };
    replayRaf = requestAnimationFrame(tick);
  }

  function scheduleDraw() {
    if (destroyed || drawRaf) return;
    drawRaf = requestAnimationFrame(() => {
      drawRaf = 0;
      drawNow();
    });
  }

  function projectToScreen(lat, lon, w, h, cWx, cWy) {
    return {
      x: lonToWorldX(lon, zoom) - cWx + w / 2,
      y: latToWorldY(lat, zoom) - cWy + h / 2,
    };
  }

  function drawTiles(tCtx, w, h, cWx, cWy) {
    // 瓦片层先铺浅纸基底与经纬网（暗底由独立瓦片画布的去饱和暖灰反色滤镜平滑转换，上层彩色轨迹零偏色）
    tCtx.fillStyle = '#f2efe9';
    tCtx.fillRect(0, 0, w, h);

    const stepDeg = zoom >= 15 ? 0.005 : (zoom >= 13 ? 0.02 : 0.05);
    const lonMin = worldXToLon(cWx - w / 2, zoom);
    const lonMax = worldXToLon(cWx + w / 2, zoom);
    const latMax = worldYToLat(cWy - h / 2, zoom);
    const latMin = worldYToLat(cWy + h / 2, zoom);

    tCtx.save();
    tCtx.strokeStyle = 'rgba(28, 27, 25, 0.065)';
    tCtx.lineWidth = 1;
    tCtx.beginPath();
    const startLon = Math.floor(lonMin / stepDeg) * stepDeg;
    for (let lo = startLon; lo <= lonMax + stepDeg; lo += stepDeg) {
      const sx = Math.round(lonToWorldX(lo, zoom) - cWx + w / 2) + 0.5;
      tCtx.moveTo(sx, 0);
      tCtx.lineTo(sx, h);
    }
    const startLat = Math.floor(latMin / stepDeg) * stepDeg;
    for (let la = startLat; la <= latMax + stepDeg; la += stepDeg) {
      const sy = Math.round(latToWorldY(la, zoom) - cWy + h / 2) + 0.5;
      tCtx.moveTo(0, sy);
      tCtx.lineTo(w, sy);
    }
    tCtx.stroke();
    tCtx.restore();

    const tileZ = Math.max(3, Math.min(19, Math.round(zoom)));
    const scale = 2 ** (zoom - tileZ);
    const scaledSize = TILE_SIZE * scale;
    const cTileWx = lonToWorldX(centerLon, tileZ);
    const cTileWy = latToWorldY(centerLat, tileZ);

    const worldLeft = cTileWx - (w / 2) / scale;
    const worldTop = cTileWy - (h / 2) / scale;
    const worldRight = cTileWx + (w / 2) / scale;
    const worldBottom = cTileWy + (h / 2) / scale;

    const txMin = Math.floor(worldLeft / TILE_SIZE);
    const txMax = Math.floor(worldRight / TILE_SIZE);
    const tyMin = Math.floor(worldTop / TILE_SIZE);
    const tyMax = Math.floor(worldBottom / TILE_SIZE);

    for (let ty = tyMin; ty <= tyMax; ty += 1) {
      for (let tx = txMin; tx <= txMax; tx += 1) {
        const entry = getTileEntry(tileZ, tx, ty, onTileReady, registeredTileEntries);
        if (entry && entry.status === 'ready' && entry.img) {
          const sx = (tx * TILE_SIZE - cTileWx) * scale + w / 2;
          const sy = (ty * TILE_SIZE - cTileWy) * scale + h / 2;
          tCtx.drawImage(entry.img, sx, sy, scaledSize + 0.6, scaledSize + 0.6);
        }
      }
    }
  }

  function drawDirectionChevrons(ctx, screenPts, color) {
    if (screenPts.length < 2) return;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    let accDist = 45;
    const spacing = compact ? 110 : 88;
    for (let i = 0; i < screenPts.length - 1; i += 1) {
      const a = screenPts[i];
      const b = screenPts[i + 1];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const segLen = Math.hypot(dx, dy);
      if (segLen < 4) continue;
      const angle = Math.atan2(dy, dx);
      while (accDist + spacing <= segLen) {
        accDist += spacing;
        const ratio = accDist / segLen;
        const cx = a.x + dx * ratio;
        const cy = a.y + dy * ratio;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(angle);
        ctx.beginPath();
        ctx.moveTo(-3.6, -3.2);
        ctx.lineTo(1.8, 0);
        ctx.lineTo(-3.6, 3.2);
        ctx.stroke();
        ctx.restore();
      }
      accDist -= segLen;
    }
    ctx.restore();
  }

  function drawNow() {
    if (destroyed) return;
    const rect = stage.getBoundingClientRect();
    const w = Math.max(160, Math.round(rect.width || (compact ? 520 : 820)));
    const h = Math.max(140, Math.round(rect.height || (compact ? 210 : 540)));

    if (!hasFittedOnce && rect.width > 40) {
      hasFittedOnce = true;
      const initFit = computeFitView(getTargetBounds(), w, h, compact ? 30 : 58);
      centerLat = initFit.lat;
      centerLon = initFit.lon;
      zoom = initFit.zoom;
      if (selectedStopIdx != null) {
        const stInit = (dayData?.stops || []).find((s) => Number(s.index) === Number(selectedStopIdx));
        if (stInit) {
          centerLat = stInit.lat;
          centerLon = stInit.lon;
          zoom = 16.0;
        }
      }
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

    const cWx = lonToWorldX(centerLon, zoom);
    const cWy = latToWorldY(centerLat, zoom);
    const isLight = mapStyle === 'light';

    // 1. 底层独立画布：仅当视野/样式变更或新瓦片到达时重绘（回放 60fps 零重复绘制瓦片）
    const nextTileKey = `${pxW}x${pxH}:${centerLat.toFixed(6)},${centerLon.toFixed(6)},${zoom.toFixed(4)}`;
    if (tilesDirty || nextTileKey !== lastTileViewKey) {
      const tCtx = tileCanvas.getContext('2d');
      if (tCtx) {
        tCtx.save();
        tCtx.scale(dpr, dpr);
        drawTiles(tCtx, w, h, cWx, cWy);
        tCtx.restore();
        lastTileViewKey = nextTileKey;
        tilesDirty = false;
      }
    }

    // 2. 上层交互画布：透明叠加柔和边缘暗角 + 荧光轨迹与锚点
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    hitTargets.length = 0;

    if (!isLight) {
      const grad = ctx.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.34, w / 2, h / 2, Math.max(w, h) * 0.78);
      grad.addColorStop(0, 'rgba(18, 17, 16, 0)');
      grad.addColorStop(1, 'rgba(18, 17, 16, 0.36)');
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, w, h);
    }

    // 2. 多日历史轨迹叠印层（7d / 14d）
    const trails = (!compact && Number(overlaySpan) > 1 && Array.isArray(overlayData?.trails))
      ? overlayData.trails
      : [];
    for (const tr of trails) {
      const pts = (tr.points || []).map(([la, lo]) => projectToScreen(la, lo, w, h, cWx, cWy));
      if (pts.length < 2) continue;
      const isHovered = hoveredHit?.kind === 'trail' && hoveredHit.date === tr.date;
      ctx.save();
      ctx.strokeStyle = isHovered
        ? (isLight ? 'rgba(20, 118, 96, 0.78)' : 'rgba(94, 234, 212, 0.72)')
        : (isLight ? 'rgba(40, 56, 72, 0.24)' : 'rgba(186, 230, 218, 0.22)');
      ctx.lineWidth = isHovered ? 3.4 : 2.1;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i].x, pts[i].y);
      ctx.stroke();
      ctx.restore();

      const midPt = pts[Math.floor(pts.length / 2)];
      hitTargets.push({
        kind: 'trail',
        date: tr.date,
        x: midPt.x,
        y: midPt.y,
        r: 18,
        poly: pts,
        tip: `${tr.label} ${tr.weekday} · ${tr.distance_display}（点击切至该日）`,
      });
    }

    // 3. 所选日轨迹分段渲染
    const comet = (!compact && (replayPlaying || replayProgress < 0.999)) ? currentCometSample() : null;
    const cutoffEpoch = comet ? comet.epoch : Infinity;
    const segments = Array.isArray(dayData?.segments) ? dayData.segments : [];

    for (const seg of segments) {
      const rawPts = Array.isArray(seg.points) ? seg.points : [];
      if (rawPts.length < 2) continue;
      const scrPts = rawPts.map((p) => ({
        ...projectToScreen(p[0], p[1], w, h, cWx, cWy),
        epoch: p[2] || 0,
        speed: Number(p[3]) || 0,
      }));

      const segEndEpoch = scrPts[scrPts.length - 1].epoch;
      const segStartEpoch = scrPts[0].epoch;
      const isFutureInReplay = comet && segStartEpoch > cutoffEpoch;

      const walkStroke = isLight ? '#0f9f74' : '#4ade80';
      const walkGlow = isLight ? 'rgba(15, 159, 116, 0.22)' : 'rgba(74, 222, 128, 0.26)';
      const transitStroke = isLight ? '#d97706' : '#f5b851';
      const transitGlow = isLight ? 'rgba(217, 119, 6, 0.20)' : 'rgba(245, 184, 81, 0.26)';

      const strokeColor = seg.mode === 'transit' ? transitStroke : walkStroke;
      const glowColor = seg.mode === 'transit' ? transitGlow : walkGlow;

      ctx.save();
      if (isFutureInReplay) ctx.globalAlpha = 0.22;

      if (seg.is_gap) {
        // 地下地铁/室内断信号：绘制优雅的微弧形虚线桥接，不硬切建筑街区
        const a = scrPts[0];
        const b = scrPts[scrPts.length - 1];
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const dist = Math.hypot(dx, dy);
        const nx = dist > 1 ? -dy / dist : 0;
        const ny = dist > 1 ? dx / dist : 0;
        const bend = Math.min(38, dist * 0.16);
        const cx = (a.x + b.x) / 2 + nx * bend;
        const cy = (a.y + b.y) / 2 + ny * bend;

        ctx.strokeStyle = isLight ? 'rgba(180, 105, 18, 0.68)' : 'rgba(245, 184, 81, 0.66)';
        ctx.lineWidth = compact ? 2.0 : 2.4;
        ctx.setLineDash([6, 6]);
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.quadraticCurveTo(cx, cy, b.x, b.y);
        ctx.stroke();
      } else if (colorMode === 'speed') {
        // 速度渐变色模式（慢绿 → 琥珀 → 快红）
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.lineWidth = compact ? 3.2 : 4.2;
        for (let i = 1; i < scrPts.length; i += 1) {
          if (comet && scrPts[i - 1].epoch > cutoffEpoch && !isFutureInReplay) break;
          const v = (scrPts[i - 1].speed + scrPts[i].speed) / 2;
          ctx.strokeStyle = speedToColor(v, isLight);
          ctx.beginPath();
          ctx.moveTo(scrPts[i - 1].x, scrPts[i - 1].y);
          ctx.lineTo(scrPts[i].x, scrPts[i].y);
          ctx.stroke();
        }
        if (!isFutureInReplay && (!comet || segEndEpoch <= cutoffEpoch)) {
          drawDirectionChevrons(
            ctx,
            scrPts,
            isLight ? 'rgba(255, 255, 255, 0.90)' : 'rgba(18, 17, 16, 0.80)',
          );
        }
      } else {
        // 发光外晕
        ctx.strokeStyle = glowColor;
        ctx.lineWidth = compact ? 6.5 : 9.0;
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.beginPath();
        ctx.moveTo(scrPts[0].x, scrPts[0].y);
        for (let i = 1; i < scrPts.length; i += 1) {
          if (comet && scrPts[i - 1].epoch > cutoffEpoch && !isFutureInReplay) break;
          ctx.lineTo(scrPts[i].x, scrPts[i].y);
        }
        ctx.stroke();

        // 核心实线
        ctx.strokeStyle = strokeColor;
        ctx.lineWidth = compact ? 2.8 : 3.6;
        ctx.beginPath();
        ctx.moveTo(scrPts[0].x, scrPts[0].y);
        for (let i = 1; i < scrPts.length; i += 1) {
          if (comet && scrPts[i - 1].epoch > cutoffEpoch && !isFutureInReplay) break;
          ctx.lineTo(scrPts[i].x, scrPts[i].y);
        }
        ctx.stroke();

        if (!isFutureInReplay && (!comet || segEndEpoch <= cutoffEpoch)) {
          drawDirectionChevrons(
            ctx,
            scrPts,
            isLight ? 'rgba(255, 255, 255, 0.88)' : 'rgba(18, 17, 16, 0.78)',
          );
        }
      }
      ctx.restore();
    }

    // 4. 起止微标（当没有停留点覆盖首尾时标出起止点）
    if (segments.length > 0) {
      const firstPt = segments[0].points?.[0];
      const lastSeg = segments[segments.length - 1];
      const lastPt = lastSeg.points?.[lastSeg.points.length - 1];
      if (firstPt) {
        const sp = projectToScreen(firstPt[0], firstPt[1], w, h, cWx, cWy);
        ctx.save();
        ctx.fillStyle = '#4ade80';
        ctx.strokeStyle = '#121110';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(sp.x, sp.y, compact ? 4.2 : 5.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }
      if (lastPt) {
        const ep = projectToScreen(lastPt[0], lastPt[1], w, h, cWx, cWy);
        ctx.save();
        ctx.fillStyle = '#f5b851';
        ctx.strokeStyle = '#121110';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(ep.x, ep.y, compact ? 4.5 : 5.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }
    }

    // 5. 照片簇锚点（完整模式下展示）
    const placedLabels = [];
    const overlapsLabel = (box) => placedLabels.some((b) => !(
      box.x + box.w < b.x || box.x > b.x + b.w || box.y + box.h < b.y || box.y > b.y + b.h
    ));

    if (!compact && Array.isArray(dayData?.photo_pins)) {
      for (const pp of dayData.photo_pins) {
        const pt = projectToScreen(pp.lat, pp.lon, w, h, cWx, cWy);
        if (pt.x < -20 || pt.x > w + 20 || pt.y < -20 || pt.y > h + 20) continue;
        ctx.save();
        ctx.fillStyle = isLight ? 'rgba(28, 27, 25, 0.82)' : 'rgba(30, 28, 26, 0.88)';
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.34)';
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, 8.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = '#f4efe6';
        ctx.font = '600 9.5px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(pp.count > 1 ? String(pp.count) : '📷', pt.x, pt.y + 0.5);
        ctx.restore();

        hitTargets.push({
          kind: 'photo',
          x: pt.x,
          y: pt.y,
          r: 12,
          tip: `${pp.time} 拍摄 ${pp.count} 张${pp.place ? ` · ${pp.place}` : ''}`,
        });
      }
    }

    // 6. 录音场次空间锚点（点击直跳录音复盘）
    const sessionPins = Array.isArray(dayData?.session_pins) ? dayData.session_pins : [];
    for (const sp of sessionPins) {
      const pt = projectToScreen(sp.lat, sp.lon, w, h, cWx, cWy);
      // 若和停留点重合，微向右上偏移 14px 避免完全遮住停留编号
      const ox = sp.stop_index ? pt.x + 14 : pt.x;
      const oy = sp.stop_index ? pt.y - 14 : pt.y;
      if (ox < -24 || ox > w + 24 || oy < -24 || oy > h + 24) continue;

      ctx.save();
      ctx.fillStyle = '#f5b851';
      ctx.strokeStyle = '#181512';
      ctx.lineWidth = 1.8;
      roundRectPath(ctx, ox - 10, oy - 9, 20, 18, 9);
      ctx.fill();
      ctx.stroke();
      // 声波三竖纹
      ctx.strokeStyle = '#181512';
      ctx.lineWidth = 1.6;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(ox - 4, oy - 2.5); ctx.lineTo(ox - 4, oy + 2.5);
      ctx.moveTo(ox, oy - 4.8); ctx.lineTo(ox, oy + 4.8);
      ctx.moveTo(ox + 4, oy - 2.5); ctx.lineTo(ox + 4, oy + 2.5);
      ctx.stroke();
      ctx.restore();

      hitTargets.push({
        kind: 'session',
        sessionId: sp.id,
        x: ox,
        y: oy,
        r: 13,
        tip: `录音 ${sp.start_time} · ${sp.title}（点击进入复盘）`,
      });
    }

    // 7. 停留点编号锚点 + 防碰撞浮动地名胶囊
    const stops = Array.isArray(dayData?.stops) ? dayData.stops : [];
    ctx.font = '600 11.5px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    for (const st of stops) {
      const pt = projectToScreen(st.lat, st.lon, w, h, cWx, cWy);
      if (pt.x < -30 || pt.x > w + 30 || pt.y < -30 || pt.y > h + 30) continue;
      const isSelected = Number(selectedStopIdx) === Number(st.index);
      const isHovered = hoveredHit?.kind === 'stop' && Number(hoveredHit.stopIndex) === Number(st.index);
      const pinR = compact ? 8.5 : (isSelected || isHovered ? 12.5 : 10.5);

      ctx.save();
      // 驻留时长光环
      if (isSelected || isHovered || (st.duration_minutes || 0) >= 45) {
        ctx.fillStyle = isSelected || isHovered
          ? 'rgba(245, 184, 81, 0.30)'
          : 'rgba(94, 234, 212, 0.16)';
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, pinR + (isSelected ? 7 : 5), 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.fillStyle = isSelected ? '#f5b851' : (isLight ? '#1c1b19' : '#f4efe6');
      ctx.strokeStyle = isSelected ? '#121110' : (isLight ? '#ffffff' : '#121110');
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, pinR, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = isSelected ? '#121110' : (isLight ? '#ffffff' : '#121110');
      ctx.font = `700 ${compact ? 9.5 : 10.5}px ui-monospace, SFMono-Regular, Menlo, monospace`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(st.index), pt.x, pt.y + 0.5);
      ctx.restore();

      hitTargets.push({
        kind: 'stop',
        stopIndex: st.index,
        stop: st,
        x: pt.x,
        y: pt.y,
        r: pinR + 5,
        tip: `${st.index}. ${st.name}（${st.start_time}${st.end_time ? `–${st.end_time}` : ''}${st.duration_display ? ` · ${st.duration_display}` : ''}）`,
      });

      // 4 方向智能避让地名胶囊（右 → 上 → 左 → 下，让更多停留点直标名称与时长）
      if (!st.is_unnamed || isSelected || isHovered) {
        const lblText = compact
          ? st.name.slice(0, 10)
          : `${st.name}${st.duration_display ? ` · ${st.duration_display}` : ''}`;
        ctx.font = '600 11.5px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
        const tw = Math.ceil(ctx.measureText(lblText).width);
        const boxW = tw + 16;
        const boxH = 23;
        const candidates = [
          { x: pt.x + pinR + 7, y: pt.y - boxH / 2, w: boxW, h: boxH },
          { x: pt.x - boxW / 2, y: pt.y - pinR - boxH - 6, w: boxW, h: boxH },
          { x: pt.x - pinR - boxW - 7, y: pt.y - boxH / 2, w: boxW, h: boxH },
          { x: pt.x - boxW / 2, y: pt.y + pinR + 6, w: boxW, h: boxH },
        ];
        const fits = (b) => b.x > 8 && b.x + b.w < w - 8 && b.y > 42 && b.y + b.h < h - 42;
        const chosen = candidates.find((c) => fits(c) && !overlapsLabel(c))
          || ((isSelected || isHovered) ? candidates.find(fits) || candidates[0] : null);
        if (chosen) {
          placedLabels.push(chosen);
          ctx.save();
          if (isLight && !isSelected) {
            ctx.shadowColor = 'rgba(28, 27, 25, 0.14)';
            ctx.shadowBlur = 8;
            ctx.shadowOffsetY = 2;
          }
          ctx.fillStyle = isSelected
            ? 'rgba(245, 184, 81, 0.96)'
            : (isLight ? 'rgba(255, 255, 255, 0.96)' : 'rgba(18, 17, 16, 0.84)');
          ctx.strokeStyle = isSelected
            ? 'rgba(18, 17, 16, 0.25)'
            : (isLight ? 'rgba(28, 27, 25, 0.10)' : 'rgba(255, 255, 255, 0.16)');
          ctx.lineWidth = 1;
          roundRectPath(ctx, chosen.x, chosen.y, chosen.w, chosen.h, 11.5);
          ctx.fill();
          ctx.shadowColor = 'transparent';
          ctx.stroke();
          ctx.fillStyle = isSelected ? '#121110' : (isLight ? '#1c1b19' : '#f4efe6');
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(lblText, chosen.x + 8, chosen.y + chosen.h / 2 + 0.5);
          ctx.restore();
        }
      }
    }

    // 8. 回放彗星头（时间滑块拖动或自动回放时展示）
    if (comet) {
      const cp = projectToScreen(comet.lat, comet.lon, w, h, cWx, cWy);
      ctx.save();
      ctx.fillStyle = 'rgba(245, 184, 81, 0.34)';
      ctx.beginPath();
      ctx.arc(cp.x, cp.y, 14, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = '#ffffff';
      ctx.strokeStyle = '#f5b851';
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cp.x, cp.y, 6.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }

    // 9. 左下角动态比例尺（m / km）
    const mpp = metersPerPixel(centerLat, zoom);
    const scaleM = niceScaleMeters(mpp * (compact ? 56 : 78));
    const barPx = Math.max(28, Math.min(120, scaleM / mpp));
    const scaleText = scaleM >= 1000 ? `${scaleM / 1000} km` : `${scaleM} m`;
    const bx = 14;
    const by = compact ? h - 14 : h - 54;
    ctx.save();
    ctx.strokeStyle = isLight ? 'rgba(28, 27, 25, 0.55)' : 'rgba(244, 239, 230, 0.52)';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(bx, by - 4);
    ctx.lineTo(bx, by);
    ctx.lineTo(bx + barPx, by);
    ctx.lineTo(bx + barPx, by - 4);
    ctx.stroke();
    ctx.fillStyle = isLight ? 'rgba(28, 27, 25, 0.68)' : 'rgba(244, 239, 230, 0.66)';
    ctx.font = '600 10px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    ctx.fillText(scaleText, bx + 4, by - 3);
    ctx.restore();

    ctx.restore();
  }

  function pickHitTarget(px, py) {
    // 优先检测点状锚点（逆序使顶层停留点优先于底层轨迹）
    for (let i = hitTargets.length - 1; i >= 0; i -= 1) {
      const t = hitTargets[i];
      if (t.kind !== 'trail') {
        if (Math.hypot(px - t.x, py - t.y) <= t.r) return t;
      }
    }
    // 再检测多日历史折线距离
    for (let i = hitTargets.length - 1; i >= 0; i -= 1) {
      const t = hitTargets[i];
      if (t.kind === 'trail' && Array.isArray(t.poly)) {
        for (let k = 0; k < t.poly.length - 1; k += 1) {
          const a = t.poly[k];
          const b = t.poly[k + 1];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const len2 = dx * dx + dy * dy;
          const u = len2 > 0 ? Math.max(0, Math.min(1, ((px - a.x) * dx + (py - a.y) * dy) / len2)) : 0;
          const dist = Math.hypot(px - (a.x + u * dx), py - (a.y + u * dy));
          if (dist <= 9) return t;
        }
      }
    }
    return null;
  }

  // 指针交互（拖拽平移、双指缩放、悬停提示、锚点点击）
  const activePointers = new Map();
  let dragStart = null;
  let movedDistance = 0;
  let pinchStartDist = 0;
  let pinchStartZoom = zoom;

  canvas.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 && ev.pointerType === 'mouse') return;
    if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
    canvas.setPointerCapture(ev.pointerId);
    activePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (activePointers.size === 1) {
      dragStart = {
        x: ev.clientX,
        y: ev.clientY,
        wx: lonToWorldX(centerLon, zoom),
        wy: latToWorldY(centerLat, zoom),
      };
      movedDistance = 0;
    } else if (activePointers.size === 2) {
      const pts = [...activePointers.values()];
      pinchStartDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
      pinchStartZoom = zoom;
    }
  });

  canvas.addEventListener('pointermove', (ev) => {
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;

    if (activePointers.has(ev.pointerId)) {
      activePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (activePointers.size === 2 && pinchStartDist > 12) {
        const pts = [...activePointers.values()];
        const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
        if (dist > 12) {
          zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, pinchStartZoom + Math.log2(dist / pinchStartDist)));
          movedDistance = 99;
          scheduleDraw();
        }
        return;
      }
      if (dragStart && activePointers.size === 1) {
        const dx = ev.clientX - dragStart.x;
        const dy = ev.clientY - dragStart.y;
        movedDistance = Math.max(movedDistance, Math.hypot(dx, dy));
        if (movedDistance > 2) {
          centerLon = worldXToLon(dragStart.wx - dx, zoom);
          centerLat = worldYToLat(dragStart.wy - dy, zoom);
          hoverTip.hidden = true;
          scheduleDraw();
        }
        return;
      }
    }

    const hit = pickHitTarget(lx, ly);
    if (hitKey(hit) !== hitKey(hoveredHit)) {
      hoveredHit = hit;
      canvas.style.cursor = hit ? 'pointer' : 'grab';
      scheduleDraw();
    }
    if (hit && hit.tip) {
      hoverTip.textContent = hit.tip;
      hoverTip.hidden = false;
      const halfW = Math.min(rect.width * 0.45, Math.max(48, (hoverTip.offsetWidth || 120) / 2));
      const clampedX = Math.min(rect.width - halfW - 10, Math.max(halfW + 10, lx));
      hoverTip.style.left = `${clampedX}px`;
      hoverTip.style.top = `${Math.max(28, ly - 12)}px`;
    } else {
      hoverTip.hidden = true;
    }
  });

  const endPointer = (ev) => {
    const wasSingleTap = activePointers.size === 1 && movedDistance < 5;
    activePointers.delete(ev.pointerId);
    if (activePointers.size === 0) dragStart = null;
    if (!wasSingleTap) return;

    const rect = canvas.getBoundingClientRect();
    const hit = pickHitTarget(ev.clientX - rect.left, ev.clientY - rect.top);
    if (!hit) {
      if (compact && typeof onExpandMap === 'function') onExpandMap();
      return;
    }
    if (hit.kind === 'stop') {
      selectedStopIdx = hit.stopIndex;
      animateTo(hit.stop.lat, hit.stop.lon, Math.max(zoom, 15.8));
      if (typeof onSelectStop === 'function') onSelectStop(hit.stop);
    } else if (hit.kind === 'session' && typeof onSelectSession === 'function') {
      onSelectSession(hit.sessionId);
    } else if (hit.kind === 'trail' && typeof onSelectDate === 'function') {
      onSelectDate(hit.date);
    }
  };

  canvas.addEventListener('pointerup', endPointer);
  canvas.addEventListener('pointercancel', (ev) => {
    activePointers.delete(ev.pointerId);
    dragStart = null;
  });
  canvas.addEventListener('pointerleave', () => {
    if (!activePointers.size) {
      hoveredHit = null;
      hoverTip.hidden = true;
      scheduleDraw();
    }
  });

  canvas.addEventListener('dblclick', (ev) => {
    ev.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const lx = ev.clientX - rect.left;
    const ly = ev.clientY - rect.top;
    const nextZ = Math.min(MAX_ZOOM, zoom + 1.0);
    const wxBefore = lonToWorldX(centerLon, zoom) + (lx - rect.width / 2);
    const wyBefore = latToWorldY(centerLat, zoom) + (ly - rect.height / 2);
    const ptLon = worldXToLon(wxBefore, zoom);
    const ptLat = worldYToLat(wyBefore, zoom);
    const nextCenterWx = lonToWorldX(ptLon, nextZ) - (lx - rect.width / 2);
    const nextCenterWy = latToWorldY(ptLat, nextZ) - (ly - rect.height / 2);
    animateTo(worldYToLat(nextCenterWy, nextZ), worldXToLon(nextCenterWx, nextZ), nextZ);
  });

  if (!compact) {
    canvas.addEventListener('wheel', (ev) => {
      ev.preventDefault();
      if (animRaf) { cancelAnimationFrame(animRaf); animRaf = 0; }
      const rect = canvas.getBoundingClientRect();
      const lx = ev.clientX - rect.left;
      const ly = ev.clientY - rect.top;
      const delta = -ev.deltaY * (ev.deltaMode === 1 ? 0.06 : 0.0022);
      const nextZ = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom + delta));
      if (Math.abs(nextZ - zoom) < 1e-4) return;

      // 保持光标指向的地理坐标在缩放前后不漂移
      const cursorLon = worldXToLon(lonToWorldX(centerLon, zoom) + (lx - rect.width / 2), zoom);
      const cursorLat = worldYToLat(latToWorldY(centerLat, zoom) + (ly - rect.height / 2), zoom);
      zoom = nextZ;
      centerLon = worldXToLon(lonToWorldX(cursorLon, nextZ) - (lx - rect.width / 2), nextZ);
      centerLat = worldYToLat(latToWorldY(cursorLat, nextZ) - (ly - rect.height / 2), nextZ);
      scheduleDraw();
    }, { passive: false });

    canvas.addEventListener('keydown', (ev) => {
      const stepPx = 48;
      if (ev.key === '+' || ev.key === '=') {
        ev.preventDefault();
        animateTo(centerLat, centerLon, Math.min(MAX_ZOOM, zoom + 0.7));
      } else if (ev.key === '-' || ev.key === '_') {
        ev.preventDefault();
        animateTo(centerLat, centerLon, Math.max(MIN_ZOOM, zoom - 0.7));
      } else if (ev.key === '0') {
        ev.preventDefault();
        fitActiveBounds(true);
      } else if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        centerLon = worldXToLon(lonToWorldX(centerLon, zoom) - stepPx, zoom);
        scheduleDraw();
      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        centerLon = worldXToLon(lonToWorldX(centerLon, zoom) + stepPx, zoom);
        scheduleDraw();
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        centerLat = worldYToLat(latToWorldY(centerLat, zoom) - stepPx, zoom);
        scheduleDraw();
      } else if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        centerLat = worldYToLat(latToWorldY(centerLat, zoom) + stepPx, zoom);
        scheduleDraw();
      }
    });
  }

  let ro = null;
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(() => scheduleDraw());
    ro.observe(stage);
  } else {
    setTimeout(scheduleDraw, 30);
  }

  function focusStop(stopIndex) {
    selectedStopIdx = stopIndex;
    const found = (dayData?.stops || []).find((s) => Number(s.index) === Number(stopIndex));
    if (found) {
      animateTo(found.lat, found.lon, Math.max(zoom, 16.0));
    } else {
      scheduleDraw();
    }
  }

  function destroy() {
    destroyed = true;
    stopReplayLoop();
    if (animRaf) cancelAnimationFrame(animRaf);
    if (drawRaf) cancelAnimationFrame(drawRaf);
    if (ro) ro.disconnect();
    for (const entry of registeredTileEntries) {
      entry.waiters?.delete(onTileReady);
    }
    registeredTileEntries.clear();
  }

  requestAnimationFrame(drawNow);

  return {
    root: stage,
    focusStop,
    fitBounds: () => fitActiveBounds(true),
    destroy,
  };
}
