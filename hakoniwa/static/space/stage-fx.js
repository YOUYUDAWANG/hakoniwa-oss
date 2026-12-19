// 动态视觉演出卡带引擎（stage-fx.js）
// 1. 内置三套高审美母版卡带：
//    - sunlit（晴窗琉璃）：Rella 晴窗插画 / 茶叙动态场景 + 丁达尔暖金微尘粒子 + 晨光半透光学琉璃材质
//    - midnight（雨夜暗房）：雨夜黑胶书房 / 动态夜雨 + 窗玻璃柔光雨丝 + 深琥珀暖金暗房材质
//    - zine（画报折页）：沼津海风咖啡馆 + 纯平纸张大色块 + 1.5px 暖炭墨线构图（无毛玻璃羽化）
// 2. 尊重 prefers-reduced-motion: reduce，动态视频与 Canvas 粒子自动静息。

import { el } from '../lib.js';
import { getAllWallpapers } from './wallpaper-data.js';

const _wallById = Object.fromEntries(getAllWallpapers().map((w) => [w.id, w.src]));

export const STAGE_CARTRIDGES = {
  sunlit: {
    id: 'sunlit',
    name: '晴窗琉璃',
    icon: 'sun',
    sceneLabel: '晴窗微风',
    wallpaper: _wallById.sunlit_morning || '',
    video: '',
    videoPoster: '',
    particleMode: 'motes',
    scheme: 'light',
  },
  midnight: {
    id: 'midnight',
    name: '雨夜暗房',
    icon: 'rain',
    sceneLabel: '东京 · 夜雨黑胶',
    wallpaper: _wallById.midnight_lamp || '',
    video: '',
    videoPoster: _wallById.midnight_lamp || '',
    particleMode: 'rain',
    scheme: 'dark',
  },
  zine: {
    id: 'zine',
    name: '画报折页',
    icon: 'zine',
    sceneLabel: '海街 · 假日画报',
    wallpaper: _wallById.washi_paper || '',
    video: '',
    videoPoster: '',
    particleMode: 'none',
    scheme: 'light',
  },
};

export const CARTRIDGE_ORDER = ['sunlit', 'midnight', 'zine'];

/** 把曲绘静区明暗、画作同色系柔暗晕与展廊暗房墙色统一落到 spaceRoot，供听歌清爽态各版式共用。
 *  2026-12-11 用户反馈：亮画上纯黑字不如暖白字舒服，统一保留暖白字 + 低存在感画作同色柔护底（绝不用 0.56 浓灰脏块）。
 *  若用户主动按快捷键锁定了歌词侧（data-art-side-lock），优先遵从用户选择并同步切到那一侧的采样色调。 */
export function applyArtToneMetrics(rootEl, eff, tints, meta) {
  if (!rootEl) return;
  rootEl.__hkArtTone = { eff, tints, meta };
  const locked = rootEl.getAttribute('data-art-side-lock');
  const side = (locked === 'left' || locked === 'right') ? locked : (eff === 'right' ? 'right' : 'left');
  rootEl.setAttribute('data-art-side', side);
  rootEl.style.setProperty('--sp-art-tint-rgb', tints?.[side] || '22 20 26');
  const sideInfo = meta?.sides?.[side] || null;
  const corners = meta?.corners || null;
  const place = sideInfo?.place;
  const inset = place?.inset ?? 4;
  rootEl.style.setProperty('--sp-verse-inset', (inset / 96 * 100).toFixed(2) + 'vw');
  rootEl.style.setProperty('--sp-verse-top', ((place?.y ?? 20) - 20) / 60 * 100 + 'vh');
  rootEl.style.setProperty('--sp-verse-center', ((side === 'right' ? 96 - inset - 16 : inset + 16) / 96 * 100) + '%');
  const sideLum = Number(place?.area.lum ?? sideInfo?.lum ?? 0.34);
  const isBright = Boolean(sideInfo?.bright) || sideLum >= 0.48;
  rootEl.setAttribute('data-art-tone', isBright ? 'bright' : (sideLum < 0.25 ? 'dark' : 'mid'));
  rootEl.setAttribute('data-art-ink', 'light');
  rootEl.setAttribute('data-colophon-ink', 'light');
  // 温和画作同色系氛围晕（0.14..0.34，大幅轻于原 0.56 脏暗块），配合暖白字多层光学影保证晴空/亮画清爽可读
  const scrimA = Math.max(0.14, Math.min(0.34, 0.14 + Math.max(0, sideLum - 0.18) * 0.40 + Math.min(0.09, (place?.area.edge || 0) / 180)));
  const scrimB = scrimA * 0.46;
  rootEl.style.setProperty('--sp-art-scrim-a', scrimA.toFixed(2));
  rootEl.style.setProperty('--sp-art-scrim-b', scrimB.toFixed(2));
  if (corners?.wallDarkRgb) rootEl.style.setProperty('--sp-gallery-wall-dark', corners.wallDarkRgb);
}

export function createStageBackdrop({ initialCartridge = 'sunlit', enableVideo = false, initialWallpaper = '', onTone = null, onWallpaperShown = null, onSongArtCleared = null } = {}) {
  let customWallpaper = String(initialWallpaper || '');   // 用户自己选的背景图；空 = 用这套主题自带的那张
  let songArtSrc = '';   // 曲绘只盖在画面上，不写进用户选的那张
  let activeId = STAGE_CARTRIDGES[initialCartridge] ? initialCartridge : 'sunlit';
  let videoOn = Boolean(enableVideo);
  let disposed = false;
  let canvasSkipped = false;
  let rafId = 0;
  let lastParticleTs = 0;
  let particles = [];

  const imgA = el('img', { class: 'sp-bg-img is-active', alt: '', fetchpriority: 'high' });
  const imgB = el('img', { class: 'sp-bg-img', alt: '', decoding: 'async', fetchpriority: 'low' });
  let frontImg = imgA;
  let backImg = imgB;

  const videoEl = el('video', {
    class: 'sp-bg-video',
    muted: true,
    loop: true,
    playsinline: true,
    preload: 'none',
    hidden: true,
  });
  videoEl.muted = true;

  const vignette = el('div', { class: 'sp-bg-vignette', 'aria-hidden': 'true' });
  const canvas = el('canvas', { class: 'sp-bg-canvas', 'aria-hidden': 'true', hidden: true });
  const root = el('div', { class: 'sp-backdrop', 'aria-hidden': 'true' }, imgA, imgB, videoEl, vignette, canvas);

  const reducedMotionMql = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : null;
  const isReduced = () => Boolean(reducedMotionMql?.matches);
  const particlesWanted = () => {
    const cfg = STAGE_CARTRIDGES[activeId];
    return !disposed && videoOn && cfg.particleMode !== 'none' && !isReduced() && !document.hidden && !canvasSkipped;
  };

  function seedParticles(mode, w, h) {
    particles = [];
    if (!videoOn || mode === 'none' || isReduced() || w <= 0 || h <= 0) return;
    const count = mode === 'rain' ? 36 : 18;
    for (let i = 0; i < count; i++) {
      if (mode === 'rain') {
        particles.push({
          x: Math.random() * w,
          y: Math.random() * h,
          len: 14 + Math.random() * 22,
          vy: 3.4 + Math.random() * 2.8,
          vx: -0.45,
          alpha: 0.12 + Math.random() * 0.2,
        });
      } else {
        // 丁达尔微尘：仅在显式开启窗外动态光影时轻量运行，静帧插画模式零重绘以保护毛玻璃纹理缓存
        particles.push({
          x: w * (0.28 + Math.random() * 0.7),
          y: Math.random() * h,
          r: 1.2 + Math.random() * 2.6,
          vy: -(0.16 + Math.random() * 0.28),
          vx: (Math.random() - 0.45) * 0.22,
          phase: Math.random() * Math.PI * 2,
          alpha: 0.22 + Math.random() * 0.36,
        });
      }
    }
  }

  function resizeCanvas() {
    if (disposed) return;
    if (!particlesWanted()) {
      canvas.hidden = true;
      if (canvas.width || canvas.height) {
        canvas.width = 0;
        canvas.height = 0;
      }
      particles = [];
      return;
    }
    canvas.hidden = false;
    const w = window.innerWidth || 1440;
    const h = window.innerHeight || 900;
    canvas.width = Math.round(w);
    canvas.height = Math.round(h);
    seedParticles(STAGE_CARTRIDGES[activeId].particleMode, w, h);
  }

  function stepParticles(ts) {
    if (!particlesWanted()) {
      rafId = 0;
      return;
    }
    if (ts - lastParticleTs < 32) {
      rafId = requestAnimationFrame(stepParticles);
      return;
    }
    lastParticleTs = ts;
    const cfg = STAGE_CARTRIDGES[activeId];
    const ctx = canvas.getContext('2d');
    const w = canvas.width || window.innerWidth || 1440;
    const h = canvas.height || window.innerHeight || 900;
    if (ctx) {
      ctx.clearRect(0, 0, w, h);
      if (cfg.particleMode === 'rain') {
        ctx.strokeStyle = 'rgba(225, 236, 255, 0.26)';
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        for (const p of particles) {
          ctx.moveTo(p.x, p.y);
          ctx.lineTo(p.x + p.vx * 3, p.y + p.len);
          p.x += p.vx;
          p.y += p.vy;
          if (p.y > h + 24) { p.y = -24; p.x = Math.random() * w; }
          if (p.x < -20) p.x = w + 10;
        }
        ctx.stroke();
      } else {
        for (const p of particles) {
          const pulse = 0.65 + 0.35 * Math.sin(ts * 0.0016 + p.phase);
          ctx.fillStyle = `rgba(255, 236, 179, ${(p.alpha * pulse).toFixed(2)})`;
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
          ctx.fill();
          p.x += p.vx;
          p.y += p.vy;
          if (p.y < -12) { p.y = h + 12; p.x = w * (0.25 + Math.random() * 0.72); }
        }
      }
    }
    rafId = requestAnimationFrame(stepParticles);
  }

  function syncLoop() {
    cancelAnimationFrame(rafId);
    rafId = 0;
    if (particlesWanted()) {
      if (canvas.hidden || !canvas.width) resizeCanvas();
      lastParticleTs = 0;
      rafId = requestAnimationFrame(stepParticles);
    } else {
      canvas.hidden = true;
      if (canvas.width || canvas.height) {
        canvas.width = 0;
        canvas.height = 0;
      }
    }
  }

  function syncVideo(cfg) {
    if (!videoOn || !cfg.video || isReduced()) {
      videoEl.pause();
      videoEl.removeAttribute('src');
      videoEl.hidden = true;
      return;
    }
    videoEl.poster = cfg.videoPoster || cfg.wallpaper;
    if (videoEl.getAttribute('src') !== cfg.video) {
      videoEl.src = cfg.video;
    }
    videoEl.hidden = false;
    videoEl.play().catch(() => { videoEl.hidden = true; });
  }

  // 估一下内容那一侧（左边三分之二）的画有多亮：0 最暗、1 最亮。按地址缓存避免每次切曲绘同步解码读像素卡主线程。
  // 顺带比一比左右两条（各约四成宽）哪边更「静」：明暗变化少、不太亮的那边放歌词（2026-11-28 用户选「全部侧边一栏式」）。
  // 两边差不多时放左边，和曲绘提示词「左侧留给歌词」一致。
  const toneCache = new Map();
  let toneTimer = 0;
  function measureTone(img) {
    const W = 96, H = 60;
    const c = document.createElement('canvas');
    c.width = W; c.height = H;
    const ctx = c.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, W, H);
    const px = ctx.getImageData(0, 0, W, H).data;
    const g = new Float32Array(W * H);
    for (let i = 0; i < W * H; i++) g[i] = (0.2126 * px[i * 4] + 0.7152 * px[i * 4 + 1] + 0.0722 * px[i * 4 + 2]) / 255;
    let sum = 0, n = 0;
    for (let y = 0; y < H; y++) for (let x = 0; x < 64; x++) { sum += g[y * W + x]; n++; }
    const sampleTint = (x0, x1) => {
      let r = 0, gr = 0, b = 0, w = 0;
      for (let y = 8; y < 52; y++) {
        for (let x = Math.max(0, x0); x < Math.min(W, x1); x++) {
          const idx = (y * W + x) * 4;
          const pr = px[idx], pg = px[idx + 1], pb = px[idx + 2];
          const sat = (Math.max(pr, pg, pb) - Math.min(pr, pg, pb)) / 255;
          const wt = 0.25 + sat * 1.6;
          r += pr * wt; gr += pg * wt; b += pb * wt; w += wt;
        }
      }
      if (!w) return '22 20 26';
      r /= w; gr /= w; b /= w;
      // 保留画作本身的蓝/暖色相并压沉成清透暗调颜料色（避免晴空/亮画上发灰发脏）
      const mx = Math.max(r, gr, b, 1);
      const scale = 42 / mx;
      const clampCh = (v) => Math.max(10, Math.min(48, Math.round(v * scale)));
      return `${clampCh(r)} ${clampCh(gr)} ${clampCh(b)}`;
    };
    // 从全画取主色相，派生亮画上的深炭颜料墨色（luminance <= 0.025，保住色温同时确保极高对比度）与展廊装裱墙/纸底色
    let hueR = 0, hueG = 0, hueB = 0, hueW = 0;
    for (let y = 4; y < H - 4; y++) {
      for (let x = 4; x < W - 4; x++) {
        const idx = (y * W + x) * 4;
        const r = px[idx], gr = px[idx + 1], b = px[idx + 2];
        const sat = (Math.max(r, gr, b) - Math.min(r, gr, b)) / 255;
        const wt = 0.2 + sat * 1.8;
        hueR += r * wt; hueG += gr * wt; hueB += b * wt; hueW += wt;
      }
    }
    const avgR = hueW ? hueR / hueW : 32;
    const avgG = hueW ? hueG / hueW : 28;
    const avgB = hueW ? hueB / hueW : 25;
    const inkMax = Math.max(avgR, avgG, avgB, 1);
    const inkScale = 36 / inkMax;
    const inkCh = (v) => Math.max(16, Math.min(42, Math.round(v * inkScale * 0.68 + 18 * 0.32)));
    const deepInkRgb = `${inkCh(avgR)} ${inkCh(avgG)} ${inkCh(avgB)}`;
    const paperCh = (base, v) => Math.max(228, Math.min(250, Math.round(base * 0.88 + v * 0.12)));
    const paperRgb = `${paperCh(245, avgR)} ${paperCh(242, avgG)} ${paperCh(236, avgB)}`;
    const wallDarkCh = (base, v) => Math.max(14, Math.min(34, Math.round(base * 0.86 + (v * 0.22) * 0.14)));
    const wallDarkRgb = `${wallDarkCh(20, avgR)} ${wallDarkCh(18, avgG)} ${wallDarkCh(16, avgB)}`;
    const analyzeRegion = (x0, x1, y0, y1) => {
      const lums = [];
      let sumL = 0, dark = 0, bright = 0, edge = 0, k = 0;
      const sx0 = Math.max(1, x0), sx1 = Math.min(W - 1, x1);
      const sy0 = Math.max(1, y0), sy1 = Math.min(H - 1, y1);
      for (let y = sy0; y < sy1; y++) {
        for (let x = sx0; x < sx1; x++) {
          const v = g[y * W + x];
          lums.push(v);
          sumL += v;
          if (v < 0.36) dark += 1;
          if (v >= 0.50) bright += 1;
          edge += Math.abs(g[y * W + x + 1] - g[y * W + x - 1]) + Math.abs(g[(y + 1) * W + x] - g[(y - 1) * W + x]);
          k += 1;
        }
      }
      if (!k) return { lum: 0.3, darkRatio: 1, brightRatio: 0, p20: 0.2, edge: 0, bright: false };
      lums.sort((a, b) => a - b);
      const meanLum = sumL / k;
      const darkRatio = dark / k;
      const brightRatio = bright / k;
      const p20 = lums[Math.floor(lums.length * 0.2)] ?? meanLum;
      const edgeScore = (edge / k) * 100;
      const isBright = (meanLum >= 0.50 && darkRatio <= 0.16 && p20 >= 0.36)
        || (meanLum >= 0.58 && darkRatio <= 0.24);
      return { lum: meanLum, darkRatio, brightRatio, p20, edge: edgeScore, bright: isBright };
    };
    // 同一张图只取样一次。通栏的整体纹理不能代表文字实际经过的区域。
    // 保留画面上部清晰的轮廓与深浅交界，避开高光，优先用连续的大色块。
    const place = (right) => {
      let best = null;
      for (const inset of [4, 12, 20]) {
        for (const y of [20, 27, 34]) {
          const x = right ? W - inset - 31 : inset;
          const area = analyzeRegion(x, x + 31, y - 6, y + 7);
          const score = area.edge + 12 * Math.max(0, area.lum - 0.48)
            + (inset - 4) * 0.14 + Math.abs(y - 24) * 0.09;
          if (!best || score < best.score) best = { score, inset, y, area };
        }
      }
      return best;
    };
    const leftRegion = analyzeRegion(0, 42, 8, 52);
    const rightRegion = analyzeRegion(54, 96, 8, 52);
    leftRegion.place = place(false);
    rightRegion.place = place(true);
    const topLeft = analyzeRegion(0, 46, 0, 15);
    const topRight = analyzeRegion(50, 96, 0, 15);
    return {
      lum: sum / n,
      side: leftRegion.place.score + topLeft.edge * 0.55
        <= rightRegion.place.score + topRight.edge * 0.55 + 0.5 ? 'left' : 'right',
      tints: { left: sampleTint(0, 44), right: sampleTint(52, 96) },
      sides: { left: leftRegion, right: rightRegion },
      corners: {
        topLeftBright: topLeft.bright,
        topRightBright: topRight.bright,
        inkRgb: deepInkRgb,
        paperRgb,
        wallDarkRgb,
      },
    };
  }
  function reportTone(img, keySrc = '') {
    if (typeof onTone !== 'function') return;
    const cacheKey = keySrc || img.currentSrc || img.getAttribute('src') || '';
    if (cacheKey && toneCache.has(cacheKey)) {
      const t = toneCache.get(cacheKey);
      onTone(t.lum, t.side, t.tints, t);
      return;
    }
    try {
      const t = measureTone(img);
      if (cacheKey) {
        if (toneCache.size >= 64 && !toneCache.has(cacheKey)) {
          toneCache.delete(toneCache.keys().next().value);
        }
        toneCache.set(cacheKey, t);
      }
      onTone(t.lum, t.side, t.tints, t);
    } catch { /* 读不了像素就按亮图处理 */ }
  }

  let swapSeq = 0;
  let pendingBackSrc = '';
  let toneSrc = '';
  function showWallpaper(src, instant, cover = false) {
    const mark = (img, on) => img.classList.toggle('is-song-cover', on);
    const seq = ++swapSeq;
    backImg.onload = null;
    backImg.onerror = null;
    // 同一张图已在前景：仅作废尚未提交的在途解码（防 A -> B -> A 竞态），保留已提交正淡出的旧底图与当前前景自己的亮度采样
    if (frontImg.getAttribute('src') === src) {
      mark(frontImg, cover);
      if (pendingBackSrc) {
        pendingBackSrc = '';
        mark(backImg, false);
        backImg.classList.remove('is-active');
        backImg.removeAttribute('src');
      }
      if (toneTimer && toneSrc !== src) {
        clearTimeout(toneTimer);
        toneTimer = 0;
        toneSrc = '';
      }
      if (frontImg.complete && frontImg.naturalWidth > 0) onWallpaperShown?.(src);
      return;
    }
    clearTimeout(toneTimer);
    toneTimer = 0;
    toneSrc = '';
    if (instant || !frontImg.getAttribute('src')) {
      pendingBackSrc = '';
      mark(frontImg, cover);
      mark(backImg, false);
      frontImg.onload = () => {
        if (!disposed && frontImg.getAttribute('src') === src) {
          onWallpaperShown?.(src);
          reportTone(frontImg, src);
        }
      };
      frontImg.src = src;
      frontImg.classList.add('is-active');
      backImg.classList.remove('is-active');
      backImg.removeAttribute('src');
    } else {
      pendingBackSrc = src;
      mark(backImg, cover);
      let settling = false;
      let done = false;
      const commitSwap = () => {
        if (done || disposed || seq !== swapSeq) return;
        done = true;
        pendingBackSrc = '';
        backImg.onload = null;
        backImg.onerror = null;
        backImg.classList.add('is-active');
        frontImg.classList.remove('is-active');
        mark(frontImg, false);
        const tmp = frontImg;
        frontImg = backImg;
        backImg = tmp;
        onWallpaperShown?.(src);
        if (toneCache.has(src)) {
          const t = toneCache.get(src);
          onTone?.(t.lum, t.side, t.tints, t);
        } else {
          toneSrc = src;
          toneTimer = setTimeout(() => {
            toneTimer = 0;
            toneSrc = '';
            if (!disposed && frontImg.getAttribute('src') === src) reportTone(frontImg, src);
          }, 260);
        }
      };
      const abortSwap = () => {
        if (done || disposed || seq !== swapSeq) return;
        done = true;
        pendingBackSrc = '';
        backImg.onload = null;
        backImg.onerror = null;
        mark(backImg, false);
        backImg.classList.remove('is-active');
        backImg.removeAttribute('src');
      };
      const finishAfterLoad = () => {
        if (settling || done || disposed || seq !== swapSeq) return;
        settling = true;
        if (typeof backImg.decode === 'function') {
          backImg.decode().then(commitSwap, () => {
            if (backImg.complete && backImg.naturalWidth > 0) commitSwap();
            else abortSwap();
          });
        } else {
          commitSwap();
        }
      };
      backImg.fetchPriority = 'high';
      backImg.onload = finishAfterLoad;
      backImg.onerror = abortSwap;
      backImg.src = src;
      if (backImg.complete && backImg.naturalWidth > 0) {
        finishAfterLoad();
      }
    }
  }

  function applyCartridge(nextId, { instant = false } = {}) {
    const cfg = STAGE_CARTRIDGES[nextId] || STAGE_CARTRIDGES.sunlit;
    activeId = cfg.id;
    const hadArt = Boolean(songArtSrc);
    songArtSrc = '';
    showWallpaper(customWallpaper || cfg.wallpaper, instant);
    if (hadArt) onSongArtCleared?.();

    syncVideo(cfg);
    resizeCanvas();
    syncLoop();
    return cfg;
  }

  function setVideoEnabled(on) {
    videoOn = Boolean(on);
    syncVideo(STAGE_CARTRIDGES[activeId]);
    resizeCanvas();
    syncLoop();
  }

  const onContentVisibility = (ev) => {
    canvasSkipped = Boolean(ev?.skipped);
    syncLoop();
  };
  root.addEventListener?.('contentvisibilityautostatechange', onContentVisibility);

  const onVis = () => {
    if (document.hidden) {
      videoEl.pause();
      cancelAnimationFrame(rafId);
      rafId = 0;
    } else {
      syncVideo(STAGE_CARTRIDGES[activeId]);
      syncLoop();
    }
  };

  window.addEventListener('resize', resizeCanvas);
  document.addEventListener('visibilitychange', onVis);
  reducedMotionMql?.addEventListener?.('change', () => {
    syncVideo(STAGE_CARTRIDGES[activeId]);
    resizeCanvas();
    syncLoop();
  });

  applyCartridge(activeId, { instant: true });

  function clearSongArt() {
    if (!songArtSrc) return;
    songArtSrc = '';
    showWallpaper(customWallpaper || STAGE_CARTRIDGES[activeId].wallpaper, false, false);
  }
  function previewSongArt(src, cover = false) {
    const next = String(src || '');
    if (!next) { clearSongArt(); return; }
    songArtSrc = next;
    // 直接加载原图，由 showWallpaper 双缓冲等原图解码到位后切换，不再先铺 ?thumb=1 小图以免卡在糊图上
    showWallpaper(next, false, Boolean(cover));
  }

  return {
    root,
    getCartridge: () => STAGE_CARTRIDGES[activeId],
    applyCartridge,
    // 换成自己选的背景图；传空串回到主题自带的那张
    applyWallpaper(src) {
      customWallpaper = String(src || '');
      // keepSongArt：晚到的服务端壁纸只垫在曲绘下面，不把正在放的曲绘掀掉
      const keep = Boolean(this.keepSongArt);
      this.keepSongArt = false;
      if (keep && songArtSrc) return;
      const hadArt = Boolean(songArtSrc);
      songArtSrc = '';
      showWallpaper(customWallpaper || STAGE_CARTRIDGES[activeId].wallpaper, false);
      if (hadArt) onSongArtCleared?.();
    },
    getWallpaper: () => customWallpaper || STAGE_CARTRIDGES[activeId].wallpaper,
    previewSongArt,
    clearSongArt,
    isCustomWallpaper: () => Boolean(customWallpaper),
    isVideoEnabled: () => videoOn,
    setVideoEnabled,
    dispose() {
      disposed = true;
      clearTimeout(toneTimer);
      cancelAnimationFrame(rafId);
      videoEl.pause();
      videoEl.removeAttribute('src');
      window.removeEventListener('resize', resizeCanvas);
      document.removeEventListener('visibilitychange', onVis);
      root.removeEventListener?.('contentvisibilityautostatechange', onContentVisibility);
    },
  };
}
