/* App-shell service worker. Static shell files are cached so the installed
   app can paint its chrome offline. Documents and API calls stay on the
   network so signed-in pages keep showing live data. */

const CACHE_NAME = "dairy-dashboard-shell-v1";

const APP_SHELL = [
  "/static/offline.html",
  "/static/manifest.webmanifest",
  "/static/css/app.css",
  "/static/js/nav-back.js",
  "/static/js/filter-persist.js",
  "/static/js/filter-collapse.js",
  "/static/img/favicon-32.png",
  "/static/img/icon-192.png",
  "/static/img/icon-512.png",
  "/static/img/icon-maskable-512.png",
  "/static/img/apple-touch-icon.png",
  "/static/img/thomasson-farms-logo.webp",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  if (request.cache === "only-if-cached" && request.mode !== "same-origin") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === "navigate") {
    event.respondWith(networkFirstDocument(request, url.searchParams.has("pwa_reload")));
    return;
  }

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(staleWhileRevalidate(request));
  }
});

async function staleWhileRevalidate(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  const network = fetch(request)
    .then((response) => {
      if (response && response.ok) {
        cache.put(request, response.clone()).catch(() => {});
      }
      return response;
    })
    .catch(() => null);
  if (cached) return cached;
  const response = await network;
  if (response) return response;
  return new Response("", { status: 504, statusText: "Offline" });
}

async function networkFirstDocument(request, bypassCache) {
  try {
    // The installed-app Refresh button navigates with ?pwa_reload= so this
    // fetch skips the HTTP cache and the handler below skips the page cache.
    return bypassCache ? await fetch(request, { cache: "reload" }) : await fetch(request);
  } catch (_error) {
    const cache = await caches.open(CACHE_NAME);
    if (!bypassCache) {
      const cached = await cache.match(request);
      if (cached) return cached;
    }
    const offline = await cache.match("/static/offline.html");
    if (offline) return offline;
    return new Response("You are offline.", {
      status: 503,
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
}
