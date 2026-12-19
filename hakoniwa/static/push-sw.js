// 只管推送的 service worker（作用域 /push/，不和主 sw.js 抢页面缓存）。收到推送显示通知，点开跳到「箱庭」里对应的页。
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('push', (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { title: '箱庭', body: e.data ? e.data.text() : '' }; }
  const isSilent = Boolean(d.silent);
  const options = {
    body: d.body || '',
    tag: d.tag || undefined,
    data: { url: d.url || '/#/space/talk' },
    renotify: !isSilent && Boolean(d.renotify),
    icon: d.icon || '/favicon.ico',
    badge: d.badge || '/favicon.ico',
    ...(isSilent ? { silent: true } : { vibrate: [200, 100, 200] }),
  };
  e.waitUntil(self.registration.showNotification(d.title || '箱庭', options));
});
self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || '/#/space/talk', self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    const w = list.find((c) => c.url.startsWith(self.location.origin));
    return w ? w.focus().then(() => w.navigate ? w.navigate(url) : null) : self.clients.openWindow(url);
  }));
});
