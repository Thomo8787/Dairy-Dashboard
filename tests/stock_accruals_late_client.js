/* Runs the Stock Accruals page script against saved rows, then clicks Frozen Closing.
   Usage: node stock_accruals_late_client.js <page-script.js> <rows.json> <month> */
const fs = require("fs");

const source = fs.readFileSync(process.argv[2], "utf8");
const data = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const month = process.argv[4];

function element(id) {
  return {
    id,
    value: "0",
    textContent: "",
    innerHTML: "",
    hidden: false,
    style: {},
    options: [],
    listeners: {},
    classList: { add() {}, remove() {}, contains: () => false },
    appendChild() {},
    scrollIntoView() {},
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const elements = {};
globalThis.document = {
  listeners: {},
  getElementById(id) {
    if (!elements[id]) elements[id] = element(id);
    return elements[id];
  },
  createElement: element,
  querySelector: () => null,
  querySelectorAll: (selector) =>
    selector === ".farm-slicer .slicer-btn.selected" ? [{ dataset: { value: "COF" } }] : [],
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  },
};
globalThis.fetch = async () => ({ ok: true, json: async () => data });

const pending = [];
globalThis.FilterLoad = {
  wrap(fn) {
    return () => pending.push(fn(new AbortController().signal));
  },
  isAbort: () => false,
};

function clickBadge() {
  const badge = { dataset: { month } };
  for (const fn of elements["table-body"].listeners.click) {
    fn({ target: { closest: () => badge } });
  }
}

(async () => {
  new Function(source)();
  await Promise.all(pending.splice(0));
  const panel = elements["late-panel"];
  const hiddenAtFirst = panel.hidden;
  const body = elements["table-body"].innerHTML;
  clickBadge();
  const opened = { hidden: panel.hidden, html: panel.innerHTML };
  clickBadge();
  process.stdout.write(
    JSON.stringify({ body, hiddenAtFirst, opened, hiddenAfterSecondClick: panel.hidden })
  );
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
