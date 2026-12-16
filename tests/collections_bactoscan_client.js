/* Runs the Collections BactoScan helpers and prints averages.
   Usage: node collections_bactoscan_client.js <collections.html> <cases.json> */
const fs = require("fs");

const source = fs.readFileSync(process.argv[2], "utf8");
const start = source.indexOf("const IQR_FACTOR");
const end = source.indexOf("function destroyChart");
if (start < 0 || end < 0 || end <= start) {
  console.error("Could not find the Collections BactoScan helpers");
  process.exit(1);
}
const helpers = source.slice(start, end);
const run = new Function(`
  let rows = [];
  let trend = {};
  let excludeOutliers = false;
  ${helpers}
  return function(sampleRows, points, options) {
    rows = sampleRows;
    trend = { ALH: points };
    excludeOutliers = !!(options && options.excludeOutliers);
    const labels = points.map((point) => point.date);
    const dates = points.map((point) => new Date(point.date + "T00:00:00"));
    const summary = summaryWithOutliers({});
    return {
      avgBactoscan: summary.avg_bactoscan,
      avgScc: summary.avg_scc,
      rolling: points.length
        ? rollingMeanAt(points, dates, points.length - 1, points.length, "bactoscan")
        : null,
      rollingScc: points.length
        ? rollingMeanAt(points, dates, points.length - 1, points.length, "scc")
        : null,
      raw: points.length ? seriesFor("ALH", "bactoscan", labels, "raw") : [],
    };
  };
`)();

const payload = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
process.stdout.write(JSON.stringify(payload.map((item) => run(item.rows, item.points || [], item.options || {}))));
