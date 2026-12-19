// 箱庭 Mac 桌面外壳桥接脚本（在 atDocumentStart 注入主窗）：
// 1. 注入 html.hk-mac-desktop 与 --hk-mac-top-inset（完整保留原版晴窗壁纸 .sp-backdrop 与清爽单顶栏 .sp-topbar）；
// 2. 支持在顶栏空白处拖拽窗口与双击缩放，绝不遮挡网页按钮或底部输入区；
// 3. 双向同步明暗外观、全屏、系统监控、灵动岛偏好与小组件音乐状态。
(() => {
  const initState = __STATE__;
  const root = document.documentElement;
  const post = (msg) => {
    try { window.webkit?.messageHandlers?.hkShell?.postMessage(msg); } catch {}
  };

  let shellState = {
    top: 0,
    full: false,
    ...(initState || {}),
  };

  const applyLayoutVars = () => {
    root.classList.add('hk-mac-desktop');
    root.style.setProperty('--hk-mac-top-inset', `${Number(shellState.top) || 0}px`);
  };
  applyLayoutVars();

  // 顶栏空白区域支持原生拖拽移动窗口与双击缩放（不拦截任何按钮、链接、输入框）
  const isTopbarEmptySpace = (target) => {
    if (!target || typeof target.closest !== 'function') return false;
    const bar = target.closest('.sp-topbar');
    if (!bar) return false;
    return !target.closest('button, a, input, select, textarea, [role="button"], .sp-posture-tabs, .sp-top-right');
  };
  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || e.detail !== 1) return;
    if (isTopbarEmptySpace(e.target)) {
      post({ windowDrag: true });
    }
  }, true);
  document.addEventListener('dblclick', (e) => {
    if (e.button !== 0) return;
    if (isTopbarEmptySpace(e.target)) {
      post({ windowZoom: true });
    }
  }, true);

  // 全屏 API 桥接到原生外壳
  let fsEl = shellState.full ? root : null;
  const def = (target, key, get) => {
    try { Object.defineProperty(target, key, { get, configurable: true }); } catch {}
  };
  def(Document.prototype, 'fullscreenEnabled', () => true);
  def(Document.prototype, 'webkitFullscreenEnabled', () => true);
  def(Document.prototype, 'fullscreenElement', () => fsEl);
  def(Document.prototype, 'webkitFullscreenElement', () => fsEl);
  Element.prototype.requestFullscreen = Element.prototype.webkitRequestFullscreen = function () {
    post({ fullscreen: true });
    return Promise.resolve();
  };
  Document.prototype.exitFullscreen = Document.prototype.webkitExitFullscreen = function () {
    post({ fullscreen: false });
    return Promise.resolve();
  };

  // WebAuthn 失败回传诊断，方便原生侧排查通行密钥
  const cred = navigator.credentials;
  if (cred && typeof cred.get === 'function') {
    for (const m of ['get', 'create']) {
      const orig = cred[m]?.bind(cred);
      if (!orig) continue;
      cred[m] = function (opts) {
        return orig(opts).catch((err) => {
          post({ webauthnError: `${m}: ${err?.name || 'Error'}: ${err?.message || String(err)}` });
          throw err;
        });
      };
    }
  }

  // 外观、模态与姿态状态同步
  let lastAppearance = '';
  let lastStatusJson = '';
  let lastModalOpen = null;
  let lastAudioEl = null;
  let systemInfoCache = null;
  let notchPrefsCache = null;

  const resolveAppearance = () => {
    const a = root.dataset.spaceAppearance || root.getAttribute('data-appearance') || '';
    if (a === 'light' || a === 'dark') return a;
    return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  };

  const detectModalOpen = () => {
    if (location.pathname.includes('voice-call')) return true;
    if (document.querySelector('dialog[open]')) return true;
    if (document.querySelector('.sp-gal-viewer:not([hidden])')) return true;
    return false;
  };

  const pushShellStatus = () => {
    const appearance = resolveAppearance();
    if (appearance !== lastAppearance) {
      lastAppearance = appearance;
      post({ appearance });
    }
    const modalOpen = detectModalOpen();
    if (modalOpen !== lastModalOpen) {
      lastModalOpen = modalOpen;
      post({ modalOpen });
    }
    const snap = window.__hkSpaceShell?.getStatusSnapshot?.();
    const spaceEl = document.querySelector('.hk-space-root');
    const rawPosture = snap?.posture
      || spaceEl?.dataset?.posture
      || (location.hash.match(/^#\/space\/([a-z0-9_-]+)/i)?.[1] || 'desk');
    const payload = {
      posture: String(rawPosture || 'desk'),
      appearance,
      decideCount: Number(snap?.decideCount || 0),
      unreadCount: Number(snap?.unreadCount || 0),
      connOffline: Boolean(snap?.connOffline || spaceEl?.dataset?.conn === 'offline'),
      sheet: Boolean(shellState.sheet),
    };
    const json = JSON.stringify(payload);
    if (json !== lastStatusJson) {
      lastStatusJson = json;
      post({ shellStatus: payload });
    }
  };

  let statusScheduled = false;
  const scheduleStatus = () => {
    if (statusScheduled) return;
    statusScheduled = true;
    requestAnimationFrame(() => {
      statusScheduled = false;
      pushShellStatus();
    });
  };

  // 轻量音乐状态上报（兼容网页内偶尔播放或小组件回传；无音栖时不覆盖独立 Tone 状态）
  const reportMusicIfPlaying = () => {
    const audio = document.querySelector('audio');
    if (audio && audio !== lastAudioEl) {
      lastAudioEl = audio;
      ['play', 'pause', 'ended', 'loadedmetadata'].forEach((ev) => {
        audio.addEventListener(ev, reportMusicIfPlaying, { passive: true });
      });
    }
    if (!audio || audio.paused && !audio.currentSrc) return;
    const ms = navigator.mediaSession?.metadata;
    if (!ms?.title) return;
    const art = Array.isArray(ms.artwork) && ms.artwork.length ? ms.artwork[ms.artwork.length - 1].src : '';
    post({
      musicState: {
        hasSong: true,
        title: String(ms.title || ''),
        artist: String(ms.artist || ''),
        album: String(ms.album || ''),
        cover: String(art || ''),
        playing: !audio.paused && !audio.ended,
        currentTime: Number(audio.currentTime || 0),
        duration: Number.isFinite(audio.duration) ? Number(audio.duration) : 0,
      },
    });
  };

  // 监听 DOM 与路由变化
  new MutationObserver(scheduleStatus).observe(root, {
    attributes: true,
    attributeFilter: ['data-space-appearance', 'data-appearance', 'class'],
  });
  let bodyObs = null;
  const bindBodyObserver = () => {
    if (bodyObs || !document.body) return;
    bodyObs = new MutationObserver(scheduleStatus);
    bodyObs.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['open', 'hidden', 'data-posture', 'data-conn'],
    });
  };
  if (document.body) {
    bindBodyObserver();
  } else {
    window.addEventListener('DOMContentLoaded', () => {
      bindBodyObserver();
      scheduleStatus();
    }, { once: true });
  }
  window.addEventListener('hashchange', scheduleStatus);
  window.addEventListener('hk-shell-status', scheduleStatus);
  window.addEventListener('hakoniwa:conn-change', scheduleStatus);
  document.addEventListener('close', scheduleStatus, true);
  window.matchMedia?.('(prefers-color-scheme: light)').addEventListener?.('change', scheduleStatus);
  scheduleStatus();

  window.__hkShell = {
    desktop: true,
    modules: true,
    get top() { return Number(shellState.top) || 0; },
    get full() { return Boolean(shellState.full); },
    get systemInfo() { return systemInfoCache; },
    get notchPrefs() { return notchPrefsCache; },
    playSfx(kind, opts = {}) {
      post({ sfx: { kind: String(kind || 'tab'), index: Number(opts?.index || 0), duck: Boolean(opts?.duck) } });
    },
    requestSystemInfo() { post({ systemInfo: { action: 'get' } }); },
    setModuleEnabled(id, enabled) { post({ module: { id: String(id || ''), enabled: Boolean(enabled) } }); },
    onSystemInfo(data) {
      systemInfoCache = data;
      window.dispatchEvent(new CustomEvent('hk-system-info', { detail: data }));
    },
    requestNotchPrefs() { post({ notchPrefs: { action: 'get' } }); },
    setNotchPrefs(patch) {
      if (patch && typeof patch === 'object') post({ notchPrefs: { action: 'set', patch } });
    },
    previewNotch() { post({ notchPrefs: { action: 'preview' } }); },
    onNotchPrefs(data) {
      notchPrefsCache = data;
      window.dispatchEvent(new CustomEvent('hk-notch-prefs', { detail: data }));
    },
    musicSeek(sec) {
      const a = document.querySelector('audio');
      if (a && Number.isFinite(Number(sec))) {
        try { a.currentTime = Math.max(0, Number(sec)); } catch {}
      }
      reportMusicIfPlaying();
    },
    syncMusicState() { reportMusicIfPlaying(); },
    set(next) {
      if (!next || typeof next !== 'object') return;
      const wasFull = Boolean(shellState.full);
      shellState = { ...shellState, ...next };
      fsEl = shellState.full ? root : null;
      applyLayoutVars();
      if (wasFull !== Boolean(shellState.full)) {
        document.dispatchEvent(new Event('fullscreenchange'));
      }
      window.dispatchEvent(new Event('resize'));
      scheduleStatus();
    },
  };
})();
