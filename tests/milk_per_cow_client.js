/* Runs the Milk per Cow page script against stub rows and prints the rendered table.
   Usage: node milk_per_cow_client.js <page-script.js> <rows.json> */
const fs = require("fs");

const source = fs.readFileSync(process.argv[2], "utf8");
const rows = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

function element(id) {
  return {
    id,
    value: "0",
    min: 0,
    max: 0,
    textContent: "",
    innerHTML: "",
    className: "",
    listeners: {},
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    querySelectorAll() {
      return [];
    },
  };
}

const elements = {};
const farmSlicer = element("farm-slicer");
farmSlicer.querySelectorAll = () => ["COF", "SFR", "ALH", "BNK"].map((value) => ({ dataset: { value } }));
elements["farm-slicer"] = farmSlicer;

const documentListeners = {};
globalThis.document = {
  getElementById(id) {
    if (!elements[id]) elements[id] = element(id);
    return elements[id];
  },
  addEventListener(type, fn) {
    (documentListeners[type] = documentListeners[type] || []).push(fn);
  },
};

let fetches = 0;
globalThis.fetch = async () => {
  fetches += 1;
  return { ok: true, json: async () => ({ rows }) };
};

const pending = [];
globalThis.FilterLoad = {
  wrap(fn) {
    return () => {
      const run = fn(new AbortController().signal);
      pending.push(run);
      return run;
    };
  },
  isAbort: () => false,
};

function cellsOf(html) {
  return [...html.matchAll(/<tr>(.*?)<\/tr>/g)].map((match) =>
    [...match[1].matchAll(/<t[dh](?: class="([^"]*)")?>(.*?)<\/t[dh]>/g)].map((cell) => ({
      cls: cell[1] || "",
      text: cell[2],
    }))
  );
}

(async () => {
  new Function(source)();
  await Promise.all(pending.splice(0));
  const firstHtml = elements["month-tables"].innerHTML;
  const fetchesBeforeSave = fetches;

  (documentListeners["milk-collection:saved"] || []).forEach((fn) =>
    fn({ detail: { message: "Saved 2 loads for Park Hall Farm." } })
  );
  await Promise.all(pending.splice(0));

  const tables = [...firstHtml.matchAll(/<section class="month-block" data-month="([^"]*)">(.*?)<\/section>/g)]
    .flatMap((month) =>
      [...month[2].matchAll(/<div class="farm-block" data-farm="([^"]*)"><h3>(.*?)<\/h3>(.*?)<\/table><\/div><\/div>/g)]
        .map((block) => ({
          month: month[1],
          farm: block[1],
          heading: block[2],
          head: cellsOf(block[3].split("<tbody>")[0]),
          rows: cellsOf(block[3].split("<tbody>")[1].split("</tbody>")[0]),
          foot: cellsOf(block[3].split("<tfoot>")[1] || ""),
        }))
    );

  process.stdout.write(
    JSON.stringify({
      tables,
      rows: cellsOf(firstHtml),
      tfoot: tables.flatMap((table) => table.foot),
      reloadedAfterSave: fetches > fetchesBeforeSave,
      statusMessage: elements["status-message"].textContent,
      statusClass: elements["status-message"].className,
    })
  );
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
