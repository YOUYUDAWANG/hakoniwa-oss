// 空间首屏引导槽位、构建清单、按需样式与姿态分块懒加载（从 space-shell.js / space-api.js 抽离）
import { api, el } from '../lib.js';
import { localWallpaperSrc, WALLPAPER_KEY, DISMISS_KEY } from './wallpaper-choice.js';

const BOARD_IDS = new Set(['economy', 'projects', 'fleet']);
const BOOT_CACHE_TTL_MS = 8000;
let _bootCache = null;
let _bootCacheAt = 0;

export function primeSpaceBootstrap(boot) {
  if (!boot || typeof boot !== 'object') return;
  _bootCache = { ...boot };
  _bootCacheAt = Date.now();
}

export function peekBootstrapViewer() {
  if (!_bootCache || Date.now() - _bootCacheAt > BOOT_CACHE_TTL_MS) return null;
  return typeof _bootCache.auth?.is_viewer === 'boolean' ? _bootCache.auth.is_viewer : null;
}

export function consumeBootstrapField(key) {
  if (!_bootCache || Date.now() - _bootCacheAt > BOOT_CACHE_TTL_MS) {
    _bootCache = null;
    return null;
  }
  const val = _bootCache[key];
  if (val == null) return null;
  delete _bootCache[key];
  if (typeof val === 'object' && val.unavailable) return null;
  return val;
}

const ASSET_VER = (() => { try { return new URL(import.meta.url).search || ''; } catch { return ''; } })();
let _distManifestCache = undefined;
export function readDistManifest() {
  if (_distManifestCache !== undefined) return _distManifestCache;
  try {
    const node = typeof document !== 'undefined' ? document.getElementById('hk-dist-manifest') : null;
    _distManifestCache = node?.textContent ? JSON.parse(node.textContent) : null;
  } catch {
    _distManifestCache = null;
  }
  return _distManifestCache;
}

let buildCheck = null;

export function isSpaceBuildMissing() {
  const entry = readDistManifest()?.appJs;
  if (typeof entry !== 'string' || !/^\/static\/dist\/app-[A-Z0-9]{8}\.js$/.test(entry)) return Promise.resolve(false);
  if (!buildCheck) {
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), 1800);
    // Bypass an earlier edge HIT; a retired bundle can still be cached there.
    buildCheck = fetch(`${entry}?asset_check=${Date.now()}`, {
      method: 'HEAD', credentials: 'omit', cache: 'no-store', redirect: 'error', signal: abort.signal,
    }).then((response) => response.status === 404 || response.status === 410)
      .catch(() => false)
      .finally(() => { clearTimeout(timer); buildCheck = null; });
  }
  return buildCheck;
}

const BEFORE_CLEAR_CSS = new Set([
  '/static/space/space-music.css',
  '/static/space/space-story.css',
]);

const POSTURE_CSS = {
  music: ['/static/space/space-music.css', '/static/space/space-story.css', '/static/space/space-music-immersion.css'],
  calendar: ['/static/space/space-calendar.css'],
  mail: ['/static/space/space-mail.css'],
  review: ['/static/space/space-review.css'],
  gallery: ['/static/space/space-gallery.css'],
  cinema: ['/static/space/space-cinema.css'],
  books: ['/static/space/space-books.css'],
  fleet: ['/static/space/ai-resources.css'],
  projects: ['/static/space/space-t3.css'],
  workshop: ['/static/space/space-t3.css', '/static/space/workshop-desk.css', '/static/space/workshop-session.css'],
  atelier: ['/static/space/space-atelier.css'],
  sanctuary: ['/static/space/space-growth.css'],
  growth: ['/static/space/space-growth.css'],
  settings: ['/static/space/space-settings.css'],
};

const cssPromises = new Map();
export function ensureCss(webPath, { marker = '', required = false } = {}) {
  let p = cssPromises.get(webPath);
  if (!p) {
    const mf = readDistManifest();
    const href = mf?.css?.[webPath] || `${webPath}${ASSET_VER}`;
    const sel = marker ? `link[${marker}]` : `link[data-hk-css="${webPath}"]`;
    let link = document.querySelector(sel);
    if (link?.sheet) {
      p = Promise.resolve();
      cssPromises.set(webPath, p);
    } else {
      const fresh = !link;
      if (fresh) {
        const attrs = { rel: 'stylesheet', href, 'data-hk-css': webPath };
        if (marker) attrs[marker] = '1';
        link = el('link', attrs);
      }
      p = new Promise((resolve, reject) => {
        const finish = (err) => {
          clearTimeout(timer);
          link.removeEventListener('load', onLoad);
          link.removeEventListener('error', onErr);
          if (err) {
            cssPromises.delete(webPath);
            link.remove();
            reject(new Error('空间样式未能加载，请刷新重试。'));
            return;
          }
          resolve();
        };
        const onLoad = () => finish(false);
        const onErr = () => finish(true);
        const timer = setTimeout(onErr, 8000);
        link.addEventListener('load', onLoad);
        link.addEventListener('error', onErr);
        if (fresh) {
          const anchor = BEFORE_CLEAR_CSS.has(webPath)
            ? (document.querySelector('link[data-hk-space-clear-css]') || document.querySelector('link[href^="/static/dist/boot-"]'))
            : null;
          if (anchor?.parentNode) anchor.parentNode.insertBefore(link, anchor);
          else document.head.append(link);
        }
      });
      cssPromises.set(webPath, p);
    }
  }
  return required ? p : p.catch(() => {});
}

export function ensureSpaceStylesheets() {
  if (readDistManifest()?.bootCss) return Promise.resolve();
  const boot = [
    ['data-os-music-css', '/static/os-music.css', false],
    ['data-hk-space-css', '/static/space/space.css', true],
    ['data-hk-desk-grok-css', '/static/space/desk-grok-hub.css', true],
    ['data-hk-space-music-chrome-css', '/static/space/space-music-chrome.css', true],
    ['data-hk-space-talk-css', '/static/space/space-talk.css', true],
    ['data-hk-space-clear-css', '/static/space/space-clear.css', true],
    ['data-hk-space-spine-css', '/static/space/space-spine.css', true],
    ['data-hk-space-motion-css', '/static/space/space-motion.css', true],
    ['data-hk-space-decide-css', '/static/space/space-decide.css', false],
    ['data-hk-space-brief-css', '/static/space/space-brief-popup.css', false],
    ['data-hk-space-launchpad-css', '/static/space/space-launchpad.css', false],
  ];
  return Promise.all(boot.map(([marker, path, required]) => ensureCss(path, { marker, required })));
}

const CSS_MARKERS = {
  '/static/space/space-mail.css': 'data-hk-space-mail-css',
  '/static/space/space-review.css': 'data-hk-space-review-css',
};

export const ensurePostureCss = (id, { required = false } = {}) => (POSTURE_CSS[id]?.length
  ? Promise.all(POSTURE_CSS[id].map((p) => ensureCss(p, { marker: CSS_MARKERS[p] || '', required })))
  : Promise.resolve());

export const loadedModules = new Map();
const chunkCache = new Map();
const POSTURE_LOADERS = {
  economy: () => import('./observatory-view.js'),
  music: () => import('./music-stage-view.js'),
  talk: () => import('./ask-view.js'),
  calendar: () => import('./calendar-view.js'),
  mail: () => import('./mail-deferred.js'),
  review: () => import('./review-deferred.js'),
  gallery: () => import('./wallpaper-picker.js'),
  cinema: () => import('./cinema-view.js'),
  books: () => import('./books-view.js'),
  workshop: () => import('./t3-workspace-view.js'),
  atelier: () => import('./atelier-view.js'),
  growth: () => import('./growth-view.js'),
  sanctuary: () => import('./sanctuary-view.js'),
  settings: () => import('./space-settings.js'),
};
export const chunkKeyFor = (id) => (BOARD_IDS.has(id) ? 'economy' : id);

export function loadPostureChunk(id) {
  const key = chunkKeyFor(id);
  if (loadedModules.has(key)) return Promise.resolve(loadedModules.get(key));
  if (chunkCache.has(key)) return chunkCache.get(key);
  const loader = POSTURE_LOADERS[key];
  if (!loader) return Promise.resolve(null);
  const p = loader().then((mod) => {
    loadedModules.set(key, mod);
    return mod;
  }).catch((err) => {
    chunkCache.delete(key);
    throw err;
  });
  chunkCache.set(key, p);
  return p;
}

export const prefetchPosture = (id) => {
  if (!id || id === 'desk') return;
  void ensurePostureCss(id);
  void loadPostureChunk(id).catch(() => {});
};

let cellarMod = null, cellarPromise = null;
export const getCellarMod = () => cellarMod;
export const loadCellar = () => (cellarMod
  ? Promise.resolve(cellarMod)
  : (cellarPromise ||= import('./cellar-dialog.js').then((m) => { cellarMod = m; return m; }).catch((e) => { cellarPromise = null; throw e; })));

let workshopDrawerPromise = null;
export const loadWorkshopDrawer = () => (workshopDrawerPromise ||= import('./workshop-drawer.js').catch((e) => { workshopDrawerPromise = null; throw e; }));

export const savedWallpaper = () => { try { return localWallpaperSrc(localStorage.getItem(WALLPAPER_KEY)); } catch { return ''; } };
export const dismissedRevision = () => { try { return localStorage.getItem(DISMISS_KEY) || ''; } catch { return ''; } };
export const clearDismissed = () => { try { localStorage.removeItem(DISMISS_KEY); } catch { /* ignore */ } };
export async function fetchServerWallpaper() {
  try {
    const primed = consumeBootstrapField('wallpaper');
    const meta = primed || await api('/api/space/wallpaper');
    if (!meta?.present || !meta.url || !meta.updated_at) return null;
    return { url: String(meta.url), updatedAt: String(meta.updated_at) };
  } catch {
    return null;
  }
}
