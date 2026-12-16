/* Reads the Home BactoScan status function and prints a few decisions.
   Usage: node home_bactoscan_client.js <home.html> */
const fs = require("fs");

const source = fs.readFileSync(process.argv[2], "utf8");
const start = source.indexOf("const BACTOSCAN_CALC_CAP = 50;");
const end = source.indexOf("function milkTempStatus");
if (start < 0 || end < 0 || end <= start) {
  console.error("Could not find bactoscanStatus");
  process.exit(1);
}
const bactoscanStatus = new Function(`${source.slice(start, end)}\nreturn bactoscanStatus;`)();

process.stdout.write(JSON.stringify({
  oneBadDay: bactoscanStatus([20, 20, 20, 20, 20, 20, 200], 24),
  highRun: bactoscanStatus([10, 10, 10, 10, 40, 45, 80], 25),
  cappedAverageStillHigh: bactoscanStatus([40, 40, 40, 40, 10, 10, 80], 33),
  fifty: bactoscanStatus([50, 50, 50], null),
  under: bactoscanStatus([29, 29, 29], null),
}));
