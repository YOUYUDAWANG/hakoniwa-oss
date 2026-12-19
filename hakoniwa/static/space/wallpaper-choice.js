// 新空间壁纸选哪一张。
// 这台浏览器自己换过的（只认站内 /static/ 路径）永远优先；
// 没有时用虹夏挂在服务端的那张；服务端也没有、或用户刚忽略了这一张，就用主题自带的默认图。
// 换上服务端那张时不要把它写进本地，否则会盖住「没自己换过」这个状态。

export const WALLPAPER_KEY = 'hk.space.wallpaper';
export const DISMISS_KEY = 'hk.space.wallpaper.dismissed';

const LOCAL_RE = /^\/static\/[\w./?=&%-]+$/;
const SERVER_PREFIX = '/api/space/wallpaper/image';

export function localWallpaperSrc(raw) {
  const v = String(raw ?? '');
  return LOCAL_RE.test(v) ? v : '';
}

export function isServerWallpaperUrl(raw) {
  const v = String(raw || '');
  if (!v.startsWith(SERVER_PREFIX)) return false;
  const rest = v.slice(SERVER_PREFIX.length);
  if (rest === '') return true;
  if (!rest.startsWith('?')) return false;
  return /^[?&\w.~%:=+-]*$/.test(rest);
}

export function chooseWallpaper({ local = '', serverUrl = '', serverRevision = '', dismissedRevision = '' } = {}) {
  const own = localWallpaperSrc(local);
  if (own) return { src: own, kind: 'local' };
  const url = String(serverUrl || '');
  const rev = String(serverRevision || '');
  const dismissed = String(dismissedRevision || '');
  if (isServerWallpaperUrl(url) && rev && rev !== dismissed) return { src: url, kind: 'server' };
  return { src: '', kind: 'default' };
}

/** Reset only the visible wallpaper. A local override is not a shared image. */
export async function resetVisibleWallpaper(visible, { post, rememberDismissed, applyDefault }) {
  const shown = visible();
  if (isServerWallpaperUrl(shown)) {
    const expected = new URLSearchParams(shown.split('?')[1]).get('v');
    if (!expected) throw new Error('背景版本不明，请刷新后再试');
    const result = await post('/api/space/wallpaper/clear?' + new URLSearchParams({ expected }), {});
    if (result?.ok !== true || result.present !== false) throw new Error('未确认换回默认，已保留当前背景');
    if (visible() !== shown) return false;
    rememberDismissed(expected);
  }
  applyDefault();
  return true;
}
