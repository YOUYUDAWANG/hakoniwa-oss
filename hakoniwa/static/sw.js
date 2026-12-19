// 只缓存页面外壳与带构建号的静态脚本/样式；接口一律直通浏览器原生网络与缓存，绝不用 reload 强刷。
const SHELL = 'alife-shell-v118';
const FILES = ['/', '/static/ui/tokens.css', '/static/ui/components.css', '/static/app.css', '/static/icon.svg', '/static/icon-192.png'];

self.addEventListener('install', (e) => e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (
    e.request.method !== 'GET'
    || url.origin !== location.origin
    || url.pathname.startsWith('/api/')
  ) return;
  if (url.pathname.startsWith('/static/nijika/')) {
    e.respondWith(caches.match(e.request).then((cached) => cached || fetch(e.request).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); }
      return r;
    })));
    return;
  }
  if (url.pathname.startsWith('/static/') && url.searchParams.has('v')) {
    e.respondWith(fetch(e.request).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request)));
    return;
  }
  // 根文档与无版本号入口先走网络重验，离线才回退缓存
  e.respondWith(fetch(e.request, { cache: 'reload' }).then((r) => {
    if (r.ok) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); }
    return r;
  }).catch(() => caches.match(e.request)));
});
