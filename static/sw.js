const SHELL = 'parflow-shell-v8';
const ASSETS = ['/', '/logo.png', '/assets/parflow.css', '/assets/alpine.min.js',
  '/assets/app.js', '/assets/flight-ui.js', '/assets/betting-ui.js', '/assets/score-journal.js', '/assets/scorecard-ui.js'];

self.addEventListener('install', event => {
  event.waitUntil(caches.open(SHELL).then(cache => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys
    .filter(key => key.startsWith('parflow-shell-') && key !== SHELL)
    .map(key => caches.delete(key)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (event.request.mode === 'navigate' && url.pathname === '/') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/')));
  } else if (ASSETS.includes(url.pathname)) {
    event.respondWith(fetch(event.request).then(response => {
      if (response.ok) {
        const copy = response.clone();
        caches.open(SHELL).then(cache => cache.put(url.pathname, copy)).catch(() => {});
      }
      return response;
    }).catch(() => caches.match(url.pathname)));
  }
});
