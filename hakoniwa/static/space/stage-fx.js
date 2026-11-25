// 动态视觉演出卡带引擎（stage-fx.js）
// 1. 内置三套视觉母版卡带：
//    - sunlit（晴窗琉璃）：暖光晨雾背景 + 暖金微尘粒子 + 半透光学琉璃材质
//    - midnight（雨夜暗房）：深炭夜色背景 + 窗玻璃柔光雨丝 + 深琥珀暗房材质
//    - zine（画报折页）：暖白和纸背景 + 纯平纸张大色块构图
// 2. 尊重 prefers-reduced-motion: reduce，动态粒子自动静息。

import { el } from '../lib.js';
import { getAllWallpapers } from './wallpaper-data.js';

const _wallById = Object.fromEntries(getAllWallpapers().map((w) => [w.id, w.src]));

export const STAGE_CARTRIDGES = {
  sunlit: {
    id: 'sunlit',
    name: '晴窗琉璃',
    icon: 'sun',
    sceneLabel: '晴窗 · 晨光微风',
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
    sceneLabel: '雨夜 · 琥珀台灯',
    wallpaper: _wallById.midnight_lamp || '',
    video: '',
    videoPoster: '',
    particleMode: 'rain',
    scheme: 'dark',
  },
  zine: {
    id: 'zine',
    name: '画报折页',
    icon: 'zine',
    sceneLabel: '和纸 · 慢读折页',
    wallpaper: _wallById.washi_paper || '',
    video: '',
    videoPoster: '',
    particleMode: 'none',
    scheme: 'light',
  },
};

export const CARTRIDGE_ORDER = ['sunlit', 'midnight', 'zine'];

export function createStageBackdrop({ initialCartridge = 'sunlit', enableVideo = false, initialWallpaper = '', onTone = null, onSongArtCleared = null } = {}) {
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

  // 估一下内容那一侧（左边三分之二）的画有多亮：0 最暗、1 最亮。暗的图上清玻璃要调厚一点，字才读得清。
  function reportTone(img) {
    if (typeof onTone !== 'function') return;
    try {
      const c = document.createElement('canvas');
      c.width = 32; c.height = 18;
      const ctx = c.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(img, 0, 0, 32, 18);
      const px = ctx.getImageData(0, 0, 21, 18).data;
      let sum = 0;
      for (let i = 0; i < px.length; i += 4) sum += 0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2];
      onTone(sum / (px.length / 4) / 255);
    } catch { /* 读不了像素就按亮图处理 */ }
  }

  function showWallpaper(src, instant, cover = false) {
    const mark = (img, on) => img.classList.toggle('is-song-cover', on);
    // 同一张图只改模糊：封面兜底和曲绘地址不同，地址没变时不要重新淡入
    if (frontImg.getAttribute('src') === src) {
      mark(frontImg, cover);
      return;
    }
    if (instant || !frontImg.getAttribute('src')) {
      mark(frontImg, cover);
      mark(backImg, false);
      frontImg.onload = () => { if (!disposed) reportTone(frontImg); };
      frontImg.src = src;
      frontImg.classList.add('is-active');
      backImg.classList.remove('is-active');
    } else {
      mark(backImg, cover);
      backImg.onload = () => {
        if (disposed) return;
        backImg.classList.add('is-active');
        frontImg.classList.remove('is-active');
        mark(frontImg, false);
        const tmp = frontImg;
        frontImg = backImg;
        backImg = tmp;
        reportTone(frontImg);
      };
      backImg.src = src;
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
      cancelAnimationFrame(rafId);
      videoEl.pause();
      videoEl.removeAttribute('src');
      window.removeEventListener('resize', resizeCanvas);
      document.removeEventListener('visibilitychange', onVis);
      root.removeEventListener?.('contentvisibilityautostatechange', onContentVisibility);
    },
  };
}
