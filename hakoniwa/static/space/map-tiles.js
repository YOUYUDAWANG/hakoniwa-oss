// 箱庭共享地理底图核心（Web Mercator EPSG:3857 投影 + 同源瓦片缓存 + 距离方位估算）
// 供复盘足迹地图（footprint-map.js）与主对话通用地点地图（place-map.js）共同复用。

export const TILE_SIZE = 256;

const TILE_CACHE = new Map();
const MAX_CACHE_TILES = 300;
const EARTH_RADIUS_M = 6371008.8;
const COMPASS_8 = ['正北', '东北', '正东', '东南', '正南', '西南', '正西', '西北'];

export function lonToWorldX(lon, zoom) {
  return ((lon + 180) / 360) * TILE_SIZE * (2 ** zoom);
}

export function latToWorldY(lat, zoom) {
  const clamped = Math.max(-85.051128, Math.min(85.051128, lat));
  const sin = Math.sin((clamped * Math.PI) / 180);
  return (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * TILE_SIZE * (2 ** zoom);
}

export function worldXToLon(wx, zoom) {
  return (wx / (TILE_SIZE * (2 ** zoom))) * 360 - 180;
}

export function worldYToLat(wy, zoom) {
  const n = Math.PI - (2 * Math.PI * wy) / (TILE_SIZE * (2 ** zoom));
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

export function metersPerPixel(lat, zoom) {
  return (156543.03392 * Math.cos((lat * Math.PI) / 180)) / (2 ** zoom);
}

export function niceScaleMeters(rawMeters) {
  const steps = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000];
  for (const s of steps) {
    if (s >= rawMeters) return s;
  }
  return 200000;
}

export function haversineMeters(lat1, lon1, lat2, lon2) {
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = (Math.sin(dLat / 2) ** 2)
    + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * (Math.sin(dLon / 2) ** 2);
  return 2 * EARTH_RADIUS_M * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
}

export function bearingDegrees(lat1, lon1, lat2, lon2) {
  const toRad = (d) => (d * Math.PI) / 180;
  const phi1 = toRad(lat1);
  const phi2 = toRad(lat2);
  const dLam = toRad(lon2 - lon1);
  const y = Math.sin(dLam) * Math.cos(phi2);
  const x = Math.cos(phi1) * Math.sin(phi2) - Math.sin(phi1) * Math.cos(phi2) * Math.cos(dLam);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

export function compassDirectionZh(deg) {
  const idx = Math.round(((deg % 360) + 360) % 360 / 45) % 8;
  return COMPASS_8[idx];
}

export function formatDistanceZh(meters) {
  if (!Number.isFinite(meters) || meters < 0) return '';
  if (meters < 1000) return `${Math.max(10, Math.round(meters / 10) * 10)} m`;
  if (meters < 10000) return `${(meters / 1000).toFixed(1)} km`;
  return `${Math.round(meters / 1000)} km`;
}

/** 根据家参照点与目的地坐标，估算方向、直线距离与城市步行参考时间（不冒充实时路网精确路径）。 */
export function formatHomeRelation(home, dest) {
  if (!home || !dest) return null;
  if (!Number.isFinite(home.lat) || !Number.isFinite(home.lon) || !Number.isFinite(dest.lat) || !Number.isFinite(dest.lon)) {
    return null;
  }
  const straightMeters = haversineMeters(home.lat, home.lon, dest.lat, dest.lon);
  if (straightMeters < 60) {
    return {
      straightMeters,
      walkMeters: Math.round(straightMeters),
      walkMinutes: 1,
      direction: '',
      shortText: '就在家附近',
      detailText: `就在家附近（约 ${Math.max(10, Math.round(straightMeters))} m）`,
    };
  }
  const dir = compassDirectionZh(bearingDegrees(home.lat, home.lon, dest.lat, dest.lon));
  // 城市街区步行折算约 1.25 倍直线距离，按 75 m/min（4.5 km/h）估算
  const walkMeters = Math.round(straightMeters * 1.25);
  const walkMinutes = Math.max(1, Math.round(walkMeters / 75));
  const distStr = formatDistanceZh(straightMeters);
  if (straightMeters <= 5000) {
    return {
      straightMeters,
      walkMeters,
      walkMinutes,
      direction: dir,
      shortText: `离家 ${distStr} · ${dir} · 步行约 ${walkMinutes} 分钟`,
      detailText: `离家向${dir}约 ${distStr} · 步行约 ${walkMinutes} 分钟`,
    };
  }
  return {
    straightMeters,
    walkMeters,
    walkMinutes,
    direction: dir,
    shortText: `离家 ${distStr} · ${dir}`,
    detailText: `离家向${dir}约 ${distStr}`,
  };
}

export function computeFitView(bounds, width, height, padding = 54, {
  minZoom = 9.5,
  maxZoom = 16.6,
  singleZoom = 16.0,
} = {}) {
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
  if (latSpan < 0.0004 && lonSpan < 0.0004) {
    return { lat: centerLat, lon: centerLon, zoom: singleZoom };
  }

  const availW = Math.max(100, width - padding * 2);
  const availH = Math.max(90, height - padding * 2);
  const wx0 = lonToWorldX(minLon, 0);
  const wx1 = lonToWorldX(maxLon, 0);
  const wy0 = latToWorldY(maxLat, 0);
  const wy1 = latToWorldY(minLat, 0);

  const zx = Math.log2(availW / Math.max(1e-6, Math.abs(wx1 - wx0)));
  const zy = Math.log2(availH / Math.max(1e-6, Math.abs(wy1 - wy0)));
  const zoom = Math.max(minZoom, Math.min(maxZoom, Math.min(zx, zy)));
  return { lat: centerLat, lon: centerLon, zoom };
}

export function retryFailedTiles() {
  for (const [k, entry] of TILE_CACHE.entries()) {
    if (entry.status === 'error') TILE_CACHE.delete(k);
  }
}

export function getTileEntry(z, x, y, onReady, registeredSet, { notifyOnError = false } = {}) {
  const maxIdx = 2 ** z;
  const wrappedX = ((x % maxIdx) + maxIdx) % maxIdx;
  if (y < 0 || y >= maxIdx) return null;
  const key = `hk:${z}:${wrappedX}:${y}`;
  const existing = TILE_CACHE.get(key);
  if (existing) {
    if (existing.status === 'pending' && onReady) {
      existing.waiters.add(onReady);
      if (notifyOnError) existing.errorWaiters.add(onReady);
      if (registeredSet) registeredSet.add(existing);
    }
    return existing;
  }
  if (TILE_CACHE.size >= MAX_CACHE_TILES) {
    const oldestKey = TILE_CACHE.keys().next().value;
    if (oldestKey) TILE_CACHE.delete(oldestKey);
  }
  const url = `/api/map/tiles/${z}/${wrappedX}/${y}.png`;
  const entry = { status: 'pending', img: null, waiters: new Set(), errorWaiters: new Set() };
  if (onReady) {
    entry.waiters.add(onReady);
    if (notifyOnError) entry.errorWaiters.add(onReady);
    if (registeredSet) registeredSet.add(entry);
  }
  TILE_CACHE.set(key, entry);

  if (typeof Image !== 'undefined') {
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => {
      entry.status = 'ready';
      entry.img = img;
      const list = [...entry.waiters];
      entry.waiters.clear();
      entry.errorWaiters.clear();
      list.forEach((fn) => { try { fn(); } catch { /* ignore */ } });
    };
    img.onerror = () => {
      entry.status = 'error';
      const list = [...entry.errorWaiters];
      entry.waiters.clear();
      entry.errorWaiters.clear();
      list.forEach((fn) => { try { fn(); } catch { /* ignore */ } });
    };
    img.src = url;
  }
  return entry;
}

export function drawBasemapTiles(tCtx, { w, h, centerLat, centerLon, zoom, onTileReady, registeredSet, notifyOnError = false }) {
  const cWx = lonToWorldX(centerLon, zoom);
  const cWy = latToWorldY(centerLat, zoom);

  // 暖纸底色 + 细腻经纬网（底图加载中或不可用时作为干净兜底）
  tCtx.fillStyle = '#f2efe9';
  tCtx.fillRect(0, 0, w, h);

  const stepDeg = zoom >= 15 ? 0.005 : (zoom >= 13 ? 0.02 : (zoom >= 10 ? 0.05 : 0.25));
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

  let total = 0;
  let ready = 0;
  let failed = 0;
  let pending = 0;

  for (let ty = tyMin; ty <= tyMax; ty += 1) {
    for (let tx = txMin; tx <= txMax; tx += 1) {
      const entry = getTileEntry(tileZ, tx, ty, onTileReady, registeredSet, { notifyOnError });
      if (!entry) continue;
      total += 1;
      if (entry.status === 'ready' && entry.img) {
        ready += 1;
        const sx = (tx * TILE_SIZE - cTileWx) * scale + w / 2;
        const sy = (ty * TILE_SIZE - cTileWy) * scale + h / 2;
        tCtx.drawImage(entry.img, sx, sy, scaledSize + 0.6, scaledSize + 0.6);
      } else if (entry.status === 'error') {
        failed += 1;
      } else {
        pending += 1;
      }
    }
  }
  return { total, ready, failed, pending };
}

export function roundRectPath(ctx, x, y, w, h, r) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}
