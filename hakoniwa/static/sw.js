// 只缓存页面外壳，接口永远走网络：数据要现查，离线时页面能打开、提示连不上就够了。
const SHELL = 'alife-shell-v116';
const FILES = ['/', '/static/ui/tokens.css', '/static/ui/components.css', '/static/app.css', '/static/icon.svg', '/static/icon-192.png', '/static/spatial.js'];

self.addEventListener('install', (e) => e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/')) return;
  if (url.pathname.startsWith('/static/assets/')) {
    e.respondWith(caches.match(e.request).then((cached) => cached || fetch(e.request, { cache: 'reload' }).then((r) => { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); return r; })));
    return;
  }
  // 外壳与脚本先走网络（reload 绕过浏览器旧 HTTP 缓存），离线才回退缓存
  e.respondWith(fetch(e.request, { cache: 'reload' }).then((r) => { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); return r; }).catch(() => caches.match(e.request)));
});
