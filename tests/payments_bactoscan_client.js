/* Renders the Payments table and prints every row.
   Usage: node payments_bactoscan_client.js <page-script.js> <payload.json> */
const fs = require("fs");

const source = fs.readFileSync(process.argv[2], "utf8");
const payload = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

function element(id) {
  return {
    id,
    value: "0",
    min: 0,
    max: 0,
    textContent: "",
    innerHTML: "",
    className: "",
    addEventListener() {},
    querySelectorAll() {
      return [];
    },
  };
}

const elements = {};
const farmSlicer = element("farm-slicer");
farmSlicer.querySelectorAll = () =>
  ["ALH", "BNK", "SFR", "COF"].map((value) => ({ dataset: { value }, classList: { contains: () => false } }));
elements["farm-slicer"] = farmSlicer;

globalThis.document = {
  getElementById(id) {
    if (!elements[id]) elements[id] = element(id);
    return elements[id];
  },
};

const pending = [];
globalThis.FilterLoad = {
  wrap(fn) {
    return () => {
      const run = fn({ aborted: false });
      pending.push(run);
      return run;
    };
  },
  isAbort: () => false,
};

globalThis.fetch = async () => ({ ok: true, json: async () => payload });

function cellsOf(html) {
  return [...html.matchAll(/<tr>(.*?)<\/tr>/g)].map((match) =>
    [...match[1].matchAll(/<t[dh](?: class="([^"]*)")?>(.*?)<\/t[dh]>/g)].map((cell) => cell[2])
  );
}

(async () => {
  new Function(source)();
  await Promise.all(pending.splice(0));
  const html = elements["month-tables"].innerHTML;
  const tables = [...html.matchAll(/<h2>(.*?)<\/h2><div class="table-wrap"><table class="pay-table">(.*?)<\/table>/g)]
    .map((match) => ({
      title: match[1],
      body: cellsOf((match[2].split("<tbody>")[1] || "").split("</tbody>")[0] || ""),
      foot: cellsOf((match[2].split("<tfoot>")[1] || "").split("</tfoot>")[0] || ""),
    }));
  process.stdout.write(JSON.stringify({ tables }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
