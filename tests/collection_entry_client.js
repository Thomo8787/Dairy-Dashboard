"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SOURCE = fs.readFileSync(path.join(__dirname, "..", "static", "js", "collection-entry.js"), "utf8");

function makeElement(id) {
  const classes = new Set();
  const listeners = {};
  const attrs = {};
  return {
    id,
    value: "",
    hidden: false,
    disabled: false,
    textContent: "",
    dataset: {},
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      contains: (name) => classes.has(name),
    },
    setAttribute(name, value) { attrs[name] = String(value); },
    removeAttribute(name) { delete attrs[name]; },
    getAttribute(name) { return name in attrs ? attrs[name] : null; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    fire(type, event) { (listeners[type] || []).forEach((fn) => fn(Object.assign({ target: this, preventDefault() {} }, event))); },
    click() { this.fire("click"); },
    focus() {},
    querySelector() { return this.inner || null; },
    querySelectorAll() { return []; },
  };
}

function makeDocument() {
  const els = {};
  const doc = {
    getElementById(id) {
      if (!els[id]) els[id] = makeElement(id);
      return els[id];
    },
    querySelectorAll() {
      return [];
    },
  };
  doc.getElementById("add-collection-modal").inner = makeElement("modal-inner");
  return doc;
}

function load() {
  const window = { crypto: { randomUUID: (() => { let n = 0; return () => "entry-id-000" + (++n); })() } };
  const context = vm.createContext({
    window,
    setTimeout,
    clearTimeout,
    AbortController,
    Promise,
    JSON,
    Number,
    String,
    Object,
    Math,
    Date,
    Array,
    encodeURIComponent,
  });
  vm.runInContext(SOURCE, context);
  return window.CollectionEntry;
}

function response(status, body, extra) {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  return Object.assign(
    { status, ok: status >= 200 && status < 300, url: "", redirected: false, text: () => Promise.resolve(text) },
    extra || {}
  );
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const noSleep = () => Promise.resolve();
const flush = () => new Promise((resolve) => setImmediate(resolve));
const SAVED = { loads_saved: 2, farm: "ALH" };

async function retriesNetworkAndGatewayErrorsWithTheSameEntryId() {
  const entry = load();
  const sent = [];
  const answers = [
    () => Promise.reject(new TypeError("Failed to fetch")),
    () => Promise.resolve(response(502, "<html>Bad gateway</html>")),
    () => Promise.resolve(response(200, SAVED)),
  ];
  const outcome = await entry.saveCollection(
    { farm: "ALH", entry_id: "same-id-123" },
    { fetch: (_url, opts) => { sent.push(JSON.parse(opts.body)); return answers[sent.length - 1](); }, sleep: noSleep }
  );
  assert.strictEqual(outcome.ok, true);
  assert.strictEqual(sent.length, 3);
  assert.deepStrictEqual(sent.map((b) => b.entry_id), ["same-id-123", "same-id-123", "same-id-123"]);
}

async function signedOutIsAClearErrorAndNotRetried() {
  const entry = load();
  let calls = 0;
  const outcome = await entry.saveCollection({}, {
    fetch: () => { calls += 1; return Promise.resolve(response(401, { error: "Authentication required." })); },
    sleep: noSleep,
  });
  assert.strictEqual(calls, 1);
  assert.match(outcome.error, /signed out/);
  assert.match(outcome.error, /numbers are still here/);

  const redirected = await entry.saveCollection({}, {
    fetch: () => Promise.resolve(response(200, "<html>login</html>", { redirected: true, url: "https://x/login?next=/" })),
    sleep: noSleep,
  });
  assert.match(redirected.error, /signed out/);
}

async function anUnconfirmedAnswerIsNeverTreatedAsSaved() {
  const entry = load();
  let calls = 0;
  const outcome = await entry.saveCollection({}, {
    fetch: () => { calls += 1; return Promise.resolve(response(200, "<html>not json</html>")); },
    sleep: noSleep,
    retryDelays: [1, 1],
  });
  assert.strictEqual(outcome.ok, undefined);
  assert.strictEqual(calls, 3);
  assert.match(outcome.error, /did not confirm/);
}

async function aValidationErrorIsShownWithoutRetrying() {
  const entry = load();
  let calls = 0;
  const outcome = await entry.saveCollection({}, {
    fetch: () => { calls += 1; return Promise.resolve(response(400, { error: "Choose a farm." })); },
    sleep: noSleep,
  });
  assert.strictEqual(calls, 1);
  assert.strictEqual(outcome.error, "Choose a farm.");
}

function startForm(doc, fetchImpl, extra) {
  const entry = load();
  const saved = [];
  const controller = entry.init(Object.assign({
    document: doc,
    fetch: fetchImpl,
    sleep: noSleep,
    confirm: () => true,
    onSaved: (data, info) => saved.push({ data, info }),
  }, extra || {}));
  doc.getElementById("add-collection-btn").click();
  doc.getElementById("add-farm").value = "BNK";
  doc.getElementById("add-date").value = "2026-12-15";
  return { controller, saved };
}

async function formWaitsForSavedLoadsBeforeTyping() {
  const doc = makeDocument();
  const day = deferred();
  const { controller } = startForm(doc, (url) => {
    assert.match(url, /collections\/manual\?farm=BNK&date=2026-12-15/);
    return day.promise;
  });
  const shown = controller.showTicketForm();
  assert.strictEqual(doc.getElementById("add-collection-fields").disabled, true);
  assert.strictEqual(doc.getElementById("add-collection-save").disabled, true);
  day.resolve(response(200, { loads: [{ volume_litres: 1800, temp_c: 3.5, sample_id: "77" }] }));
  await shown;
  assert.strictEqual(doc.getElementById("add-load1-vol").value, 1800);
  assert.strictEqual(doc.getElementById("add-load1-temp").value, "3.50");
  assert.strictEqual(doc.getElementById("add-collection-fields").disabled, false);
  assert.strictEqual(doc.getElementById("add-collection-save").disabled, false);
}

async function aFailedDayLoadBlocksSavingAndOffersReload() {
  const doc = makeDocument();
  let fail = true;
  const { controller } = startForm(doc, () =>
    fail ? Promise.reject(new TypeError("Failed to fetch")) : Promise.resolve(response(200, { loads: [] }))
  );
  await controller.showTicketForm();
  assert.strictEqual(doc.getElementById("add-collection-save").disabled, true);
  assert.strictEqual(doc.getElementById("add-collection-reload").hidden, false);
  assert.match(doc.getElementById("add-collection-error").textContent, /Could not load/);
  fail = false;
  doc.getElementById("add-collection-reload").click();
  await flush();
  await flush();
  assert.strictEqual(doc.getElementById("add-collection-save").disabled, false);
  assert.strictEqual(doc.getElementById("add-collection-error").hidden, true);
}

async function saveDisablesTheButtonKeepsValuesOnFailureAndResendsTheSameId() {
  const doc = makeDocument();
  const posts = [];
  let pending = null;
  const fetchImpl = (url, opts) => {
    if (!opts || opts.method !== "POST") return Promise.resolve(response(200, { loads: [] }));
    posts.push(JSON.parse(opts.body));
    pending = deferred();
    return pending.promise;
  };
  const { controller, saved } = startForm(doc, fetchImpl, { retryDelays: [] });
  await controller.showTicketForm();
  doc.getElementById("add-load1-vol").value = "1800";
  doc.getElementById("add-load1-sample").value = "4521";

  const modal = doc.getElementById("add-collection-modal");
  const form = doc.getElementById("add-collection-form");
  form.fire("submit");
  const save = doc.getElementById("add-collection-save");
  assert.strictEqual(save.disabled, true);
  assert.ok(save.classList.contains("is-syncing"));
  form.fire("submit");
  doc.getElementById("add-collection-cancel").click();
  modal.fire("click", { target: modal });
  await flush();
  assert.strictEqual(posts.length, 1, "a second press while saving must not send again");
  assert.ok(modal.classList.contains("open"), "the dialog stays open while saving");

  pending.resolve(response(504, "<html>Gateway timeout</html>"));
  await flush();
  await flush();
  assert.strictEqual(save.disabled, false);
  assert.ok(modal.classList.contains("open"));
  assert.strictEqual(doc.getElementById("add-load1-vol").value, "1800");
  assert.strictEqual(doc.getElementById("add-load1-sample").value, "4521");
  assert.match(doc.getElementById("add-collection-error").textContent, /not be saved twice/);
  assert.strictEqual(saved.length, 0);

  form.fire("submit");
  await flush();
  assert.strictEqual(posts.length, 2);
  assert.strictEqual(posts[1].entry_id, posts[0].entry_id, "pressing Save again resends the same save");
  pending.resolve(response(200, { loads_saved: 1, already_saved: true }));
  await flush();
  await flush();
  assert.ok(!modal.classList.contains("open"));
  assert.strictEqual(saved.length, 1);
  assert.match(saved[0].info.message, /^Saved 1 load for BNK on 15 Dec 2026\.$/);

  doc.getElementById("add-collection-btn").click();
  doc.getElementById("add-farm").value = "BNK";
  doc.getElementById("add-date").value = "2026-12-15";
  await controller.showTicketForm();
  doc.getElementById("add-load1-vol").value = "1800";
  doc.getElementById("add-load1-sample").value = "4521";
  form.fire("submit");
  await flush();
  assert.notStrictEqual(posts[2].entry_id, posts[0].entry_id, "a new entry after a confirmed save gets a new id");
  pending.resolve(response(200, { loads_saved: 1 }));
  await flush();
  await flush();
}

async function changedNumbersGetANewEntryId() {
  const doc = makeDocument();
  const posts = [];
  const fetchImpl = (url, opts) => {
    if (!opts || opts.method !== "POST") return Promise.resolve(response(200, { loads: [] }));
    posts.push(JSON.parse(opts.body));
    return Promise.resolve(response(503, ""));
  };
  const { controller } = startForm(doc, fetchImpl, { retryDelays: [] });
  await controller.showTicketForm();
  doc.getElementById("add-load1-vol").value = "1800";
  await controller.submit();
  doc.getElementById("add-load1-vol").value = "1850";
  await controller.submit();
  assert.strictEqual(posts.length, 2);
  assert.notStrictEqual(posts[0].entry_id, posts[1].entry_id);
}

async function blankFormIsCaughtBeforeSending() {
  const doc = makeDocument();
  let posts = 0;
  const { controller } = startForm(doc, (url, opts) => {
    if (opts && opts.method === "POST") posts += 1;
    return Promise.resolve(response(200, { loads: [] }));
  });
  await controller.showTicketForm();
  await controller.submit();
  assert.strictEqual(posts, 0);
  assert.match(doc.getElementById("add-collection-error").textContent, /at least one load/);
}

(async () => {
  const tests = [
    retriesNetworkAndGatewayErrorsWithTheSameEntryId,
    signedOutIsAClearErrorAndNotRetried,
    anUnconfirmedAnswerIsNeverTreatedAsSaved,
    aValidationErrorIsShownWithoutRetrying,
    formWaitsForSavedLoadsBeforeTyping,
    aFailedDayLoadBlocksSavingAndOffersReload,
    saveDisablesTheButtonKeepsValuesOnFailureAndResendsTheSameId,
    changedNumbersGetANewEntryId,
    blankFormIsCaughtBeforeSending,
  ];
  for (const test of tests) {
    try {
      await test();
    } catch (err) {
      console.error("FAILED: " + test.name);
      console.error(err);
      process.exit(1);
    }
  }
  console.log("ok " + tests.length);
})();
