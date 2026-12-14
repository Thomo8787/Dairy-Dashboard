/* App-shell service worker. Static shell files are cached so the installed
   app can paint its chrome offline. Documents and API calls stay on the
   network so signed-in pages keep showing live data. */

const CACHE_NAME = "dairy-dashboard-shell-v3";

const APP_SHELL = [
  "/static/offline.html",
  "/static/gateway.html",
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

async function gatewayDocument() {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match("/static/gateway.html");
  if (cached) return cached;
  return new Response(GATEWAY_HTML, {
    status: 200,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}

const GATEWAY_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#1f3a2c">
  <title>Dashboard did not respond</title>
  <style>
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #eef2ec; color: #1a2a1f; font-family: "Segoe UI", sans-serif; }
    main { max-width: 28rem; padding: 2rem; }
    h1 { font-size: 1.5rem; margin: 0 0 0.5rem; color: #1f3a2c; }
    p { margin: 0 0 1rem; line-height: 1.5; }
    button, a { font: inherit; }
    button { background: #1f3a2c; color: #fff; border: 0; border-radius: 6px; padding: 0.55rem 1rem; cursor: pointer; }
    a { display: inline-block; margin-left: 0.75rem; color: #1f3a2c; }
  </style>
</head>
<body>
  <main>
    <h1>The dashboard did not respond</h1>
    <p>This page did not load. You can try it again without closing the app.</p>
    <button type="button" id="gateway-retry">Refresh</button>
    <a href="/">Home</a>
  </main>
  <script>
    document.getElementById("gateway-retry").addEventListener("click", function () {
      var url = new URL(window.location.href);
      url.searchParams.set("pwa_reload", String(Date.now()));
      window.location.replace(url.toString());
    });
  </script>
</body>
</html>`;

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
    const response = bypassCache ? await fetch(request, { cache: "reload" }) : await fetch(request);
    if (response.status === 502 || response.status === 503 || response.status === 504) {
      const gateway = await gatewayDocument();
      if (gateway) return gateway;
    }
    return response;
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
