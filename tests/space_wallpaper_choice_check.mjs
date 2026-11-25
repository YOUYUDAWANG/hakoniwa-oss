import assert from 'node:assert/strict';
import { chooseWallpaper, localWallpaperSrc, isServerWallpaperUrl } from '../hakoniwa/static/space/wallpaper-choice.js';

const local = '/static/nijika/os_wall_artist_rella_sunlit_window.webp';
const server = '/api/space/wallpaper/image?v=2026-11-13T12%3A00%3A00.123456%2B09%3A00';
const rev = '2026-11-13T12:00:00.123456+09:00';

assert.equal(localWallpaperSrc(local), local);
assert.equal(localWallpaperSrc('javascript:alert(1)'), '');
assert.equal(localWallpaperSrc('https://evil.example/x.png'), '');
assert.equal(localWallpaperSrc(server), '');
assert.equal(isServerWallpaperUrl(server), true);
assert.equal(isServerWallpaperUrl('/api/space/wallpaper/image/../../etc/passwd'), false);
assert.equal(isServerWallpaperUrl('https://evil.example/api/space/wallpaper/image'), false);

const own = chooseWallpaper({ local, serverUrl: server, serverRevision: rev, dismissedRevision: '' });
assert.deepEqual(own, { src: local, kind: 'local' });

const hung = chooseWallpaper({ local: '', serverUrl: server, serverRevision: rev, dismissedRevision: '' });
assert.deepEqual(hung, { src: server, kind: 'server' });

const ignored = chooseWallpaper({ local: '', serverUrl: server, serverRevision: rev, dismissedRevision: rev });
assert.deepEqual(ignored, { src: '', kind: 'default' });

const newer = chooseWallpaper({ local: '', serverUrl: server, serverRevision: rev + '1', dismissedRevision: rev });
assert.equal(newer.kind, 'server');

const none = chooseWallpaper({ local: '', serverUrl: '', serverRevision: '', dismissedRevision: '' });
assert.deepEqual(none, { src: '', kind: 'default' });

const garbageLocal = chooseWallpaper({
  local: 'https://evil.example/x.png',
  serverUrl: server,
  serverRevision: rev,
  dismissedRevision: '',
});
assert.equal(garbageLocal.kind, 'server');
assert.equal(garbageLocal.src, server);
