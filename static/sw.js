/* App-shell service worker. Static shell files are cached so the installed
   app can paint its chrome offline. Documents and API calls stay on the
   network so signed-in pages keep showing live data. */

const CACHE_NAME = "dairy-dashboard-shell-v9";

const APP_SHELL = [
  "/static/offline.html",
  "/static/gateway.html",
  "/static/manifest.webmanifest",
  "/static/css/app.css",
  "/static/js/nav-back.js",
  "/static/js/filter-load.js",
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
    .actions { display: flex; align-items: center; gap: 0.75rem; }
    .btn { appearance: none; border: none; border-radius: 10px; background: #2f6b45; color: #fff; font: inherit; font-weight: 600; padding: 0.7rem 1rem; cursor: pointer; display: inline-flex; align-items: center; }
    .btn:hover { filter: brightness(1.05); }
    .btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .btn.is-syncing { opacity: 1; pointer-events: none; gap: 0.55rem; }
    .btn .btn-busy { display: none; align-items: center; gap: 0.5rem; }
    .btn.is-syncing .btn-label { display: none; }
    .btn.is-syncing .btn-busy { display: inline-flex; }
    .sync-spinner { width: 0.95rem; height: 0.95rem; border: 2px solid rgba(255, 255, 255, 0.35); border-top-color: #fff; border-radius: 50%; animation: sync-spin 0.7s linear infinite; flex: 0 0 auto; }
    @keyframes sync-spin { to { transform: rotate(360deg); } }
    a { font: inherit; color: #2f6b45; }
    .gateway-status { margin: 0.85rem 0 0; color: #9a3412; font-weight: 600; }
    .gateway-status[hidden] { display: block; visibility: hidden; }
  </style>
</head>
<body>
  <main>
    <h1>The dashboard did not respond</h1>
    <p>This page did not load. You can try it again without closing the app.</p>
    <div class="actions">
      <button type="button" class="btn" id="gateway-retry">
        <span class="btn-label">Refresh</span>
        <span class="btn-busy"><span class="sync-spinner" aria-hidden="true"></span>Trying again…</span>
      </button>
      <a href="/">Home</a>
    </div>
    <p class="gateway-status" id="gateway-status" role="status" hidden>It still did not load. Try again in a moment.</p>
  </main>
  <script>
    (function () {
      // The service worker serves this page in place of the URL that failed,
      // so window.location is the page to retry. ?pwa_reload= makes the worker
      // fetch it from the network, skipping every cache.
      var RELOAD_PARAM = "pwa_reload";
      var RETRY_KEY = "dairyDashboard.gatewayRetry";
      var RETRY_TIMEOUT_MS = 60000;
      var button = document.getElementById("gateway-retry");
      var status = document.getElementById("gateway-status");
      var timer = null;

      function readRetry() {
        try { return sessionStorage.getItem(RETRY_KEY); } catch (_err) { return null; }
      }

      function writeRetry(value) {
        try {
          if (value) sessionStorage.setItem(RETRY_KEY, value);
          else sessionStorage.removeItem(RETRY_KEY);
        } catch (_err) {}
      }

      function idle(failed) {
        if (timer) clearTimeout(timer);
        timer = null;
        button.disabled = false;
        button.classList.remove("is-syncing");
        button.removeAttribute("aria-busy");
        status.hidden = !failed;
      }

      function retry() {
        if (button.disabled) return;
        var token = String(Date.now());
        var url = new URL(window.location.href);
        url.searchParams.set(RELOAD_PARAM, token);
        writeRetry(token);
        button.disabled = true;
        button.classList.add("is-syncing");
        button.setAttribute("aria-busy", "true");
        status.hidden = true;
        timer = setTimeout(function () {
          writeRetry(null);
          if (typeof window.stop === "function") window.stop();
          idle(true);
        }, RETRY_TIMEOUT_MS);
        window.location.replace(url.toString());
      }

      var here = new URL(window.location.href);
      var token = here.searchParams.get(RELOAD_PARAM);
      var retried = token !== null && token === readRetry();
      writeRetry(null);
      if (token !== null) {
        here.searchParams.delete(RELOAD_PARAM);
        try {
          window.history.replaceState(window.history.state, "", here.pathname + here.search + here.hash);
        } catch (_err) {}
      }
      idle(retried);

      button.addEventListener("click", retry);
      window.addEventListener("pageshow", function (event) {
        if (event.persisted) idle(false);
      });
    })();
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
    } else if (self.navigator.onLine !== false) {
      // A Refresh from the gateway page that still cannot reach the server
      // goes back to that page so it can say the retry failed.
      return gatewayDocument();
    }
    const offline = await cache.match("/static/offline.html");
    if (offline) return offline;
    return new Response("You are offline.", {
      status: 503,
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
}
