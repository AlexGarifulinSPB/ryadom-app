const CACHE_NAME = "ryadom-shell-v8";
const SHELL_ASSETS = [
  "/static/styles.css?v=0.3.3",
  "/static/media.js?v=0.3.3",
  "/static/app.js?v=0.3.3",
  "/static/icon.svg",
  "/manifest.webmanifest"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") {
    return;
  }
  const url = new URL(event.request.url);
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/invite/") ||
    url.pathname.startsWith("/r/") ||
    url.pathname.startsWith("/join/") ||
    url.pathname === "/" ||
    url.pathname === "/register"
  ) {
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
