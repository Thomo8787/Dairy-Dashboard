"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const STATIC = path.join(__dirname, "..", "static");
const PAGE = fs.readFileSync(path.join(STATIC, "gateway.html"), "utf8");
const SW = fs.readFileSync(path.join(STATIC, "sw.js"), "utf8");

function element() {
  const classes = new Set();
  const listeners = {};
  return {
    disabled: false,
    hidden: true,
    attrs: {},
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
    },
    setAttribute(name, value) { this.attrs[name] = value; },
    removeAttribute(name) { delete this.attrs[name]; },
    addEventListener(type, fn) { listeners[type] = fn; },
    fire(type, event) { listeners[type](event || {}); },
  };
}

function loadGateway(href, stored) {
  const script = PAGE.match(/<script>([\s\S]*?)<\/script>/)[1];
  const button = element();
  const status = element();
  const storage = new Map(stored ? Object.entries(stored) : []);
  const timers = [];
  const calls = { replace: [], replaceState: [], stop: 0 };
  const windowListeners = {};
  const window = {
    location: {
      href,
      replace: (url) => calls.replace.push(url),
    },
    history: {
      state: null,
      replaceState: (_state, _title, url) => calls.replaceState.push(url),
    },
    stop: () => { calls.stop += 1; },
    addEventListener: (type, fn) => { windowListeners[type] = fn; },
  };
  const context = {
    window,
    URL,
    String,
    document: {
      getElementById: (id) => ({ "gateway-retry": button, "gateway-status": status })[id],
    },
    sessionStorage: {
      getItem: (key) => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => storage.set(key, String(value)),
      removeItem: (key) => storage.delete(key),
    },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
    Date: { now: () => 1700000000000 },
  };
  vm.runInNewContext(script, context);
  return { button, status, storage, timers, calls, windowListeners };
}

// The inline copy in the worker must match the cached page.
const inline = SW.match(/const GATEWAY_HTML = `([\s\S]*?)`;/)[1];
assert.strictEqual(inline, PAGE.trimEnd(), "sw.js GATEWAY_HTML is out of date with static/gateway.html");

// Refresh shows that it is working and retries the URL that failed.
{
  const page = loadGateway("https://dashboard.example/events/disease?farm=ALH");
  assert.strictEqual(page.status.hidden, true);
  assert.strictEqual(page.button.disabled, false);
  page.button.fire("click");
  assert.strictEqual(page.button.disabled, true);
  assert.ok(page.button.classList.contains("is-syncing"));
  assert.strictEqual(page.calls.replace.length, 1);
  const target = new URL(page.calls.replace[0]);
  assert.strictEqual(target.pathname, "/events/disease");
  assert.strictEqual(target.searchParams.get("farm"), "ALH");
  assert.strictEqual(target.searchParams.get("pwa_reload"), "1700000000000");
  assert.strictEqual(page.storage.get("dairyDashboard.gatewayRetry"), "1700000000000");

  page.button.fire("click");
  assert.strictEqual(page.calls.replace.length, 1, "a second click while busy must not retry again");

  assert.strictEqual(page.timers.length, 1);
  assert.ok(page.timers[0].ms >= 30000);
  page.timers[0].fn();
  assert.strictEqual(page.calls.stop, 1, "a retry that times out is stopped");
  assert.strictEqual(page.button.disabled, false);
  assert.ok(!page.button.classList.contains("is-syncing"));
  assert.strictEqual(page.status.hidden, false);
}

// When the retry comes back to this page, it says so and drops the marker.
{
  const page = loadGateway(
    "https://dashboard.example/events/disease?farm=ALH&pwa_reload=1700000000000",
    { "dairyDashboard.gatewayRetry": "1700000000000" }
  );
  assert.strictEqual(page.status.hidden, false);
  assert.strictEqual(page.button.disabled, false);
  assert.deepStrictEqual(page.calls.replaceState, ["/events/disease?farm=ALH"]);
  assert.strictEqual(page.storage.has("dairyDashboard.gatewayRetry"), false);
}

// A reload from the top bar is not this page's retry, so no failure line.
{
  const page = loadGateway("https://dashboard.example/home?pwa_reload=123");
  assert.strictEqual(page.status.hidden, true);
  assert.deepStrictEqual(page.calls.replaceState, ["/home"]);
}

function loadWorker({ online = true } = {}) {
  const listeners = {};
  const fetchCalls = [];
  const store = new Map([
    ["/static/gateway.html", { body: "cached gateway" }],
    ["/static/offline.html", { body: "cached offline" }],
  ]);
  const cache = {
    match: async (key) => store.get(typeof key === "string" ? key : new URL(key.url).pathname + new URL(key.url).search) || undefined,
    put: async () => {},
    addAll: async () => {},
  };
  const env = {
    next: null,
    fetchCalls,
    store,
    dispatch(request) {
      let responded = null;
      listeners.fetch({ request, respondWith: (promise) => { responded = promise; } });
      return responded;
    },
  };
  const self = {
    location: { origin: "https://dashboard.example" },
    navigator: { onLine: online },
    addEventListener: (type, fn) => { listeners[type] = fn; },
    skipWaiting: () => {},
    clients: { claim: () => {} },
  };
  vm.runInNewContext(SW, {
    self,
    URL,
    caches: { open: async () => cache, keys: async () => [], delete: async () => true },
    fetch: async (request, init) => {
      fetchCalls.push({ url: request.url, init });
      return env.next(request, init);
    },
    Response: function Response(body, init) { this.body = body; Object.assign(this, init); },
    Promise,
  });
  return env;
}

function navigate(url) {
  return { url, method: "GET", mode: "navigate", cache: "default" };
}

(async () => {
  // The retry goes to the network for the original URL, skipping the HTTP cache.
  {
    const sw = loadWorker();
    sw.next = async () => ({ status: 200, body: "real page" });
    const response = await sw.dispatch(navigate("https://dashboard.example/events/disease?farm=ALH&pwa_reload=1"));
    assert.strictEqual(response.body, "real page");
    assert.strictEqual(sw.fetchCalls.length, 1);
    assert.strictEqual(sw.fetchCalls[0].url, "https://dashboard.example/events/disease?farm=ALH&pwa_reload=1");
    assert.strictEqual(sw.fetchCalls[0].init.cache, "reload");
  }

  // A retry that gets a gateway error shows the gateway page again.
  {
    const sw = loadWorker();
    sw.next = async () => ({ status: 502 });
    const response = await sw.dispatch(navigate("https://dashboard.example/home?pwa_reload=1"));
    assert.strictEqual(response.body, "cached gateway");
  }

  // A retry that cannot reach the server while online comes back to the
  // gateway page, never to a cached copy of the page.
  {
    const sw = loadWorker();
    sw.store.set("/home?pwa_reload=1", { body: "stale page" });
    sw.next = async () => { throw new TypeError("Failed to fetch"); };
    const response = await sw.dispatch(navigate("https://dashboard.example/home?pwa_reload=1"));
    assert.strictEqual(response.body, "cached gateway");
  }

  // Offline devices still get the offline page.
  {
    const sw = loadWorker({ online: false });
    sw.next = async () => { throw new TypeError("Failed to fetch"); };
    const response = await sw.dispatch(navigate("https://dashboard.example/home?pwa_reload=1"));
    assert.strictEqual(response.body, "cached offline");
  }

  console.log("gateway retry ok");
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
