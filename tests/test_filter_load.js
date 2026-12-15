/* Debounce and abort behaviour for static/js/filter-load.js. Run with node. */
const assert = require("assert");
const path = require("path");

require(path.join(__dirname, "..", "static", "js", "filter-load.js"));

const { FilterLoad } = globalThis;
FilterLoad.delay = 40;

function abortError() {
  const err = new Error("aborted");
  err.name = "AbortError";
  return err;
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function testBurstRunsOnlyTheLastTask() {
  const lane = FilterLoad.lane();
  const seen = [];
  const first = lane.schedule(async (_signal, extra) => {
    seen.push(["run", extra]);
    return extra;
  });
  const second = lane.schedule(async () => {
    seen.push("second");
    return "second";
  });
  const third = lane.schedule(async () => {
    seen.push("third");
    return "third";
  });
  const [a, b, c] = await Promise.all([first, second, third]);
  assert.deepStrictEqual(seen, ["third"]);
  assert.strictEqual(a, "third");
  assert.strictEqual(b, "third");
  assert.strictEqual(c, "third");
}

async function testInFlightRequestIsAborted() {
  const lane = FilterLoad.lane();
  let aborted = false;
  const stale = lane.now(async (signal) => {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(resolve, 500);
      signal.addEventListener("abort", () => {
        clearTimeout(timer);
        aborted = true;
        reject(abortError());
      });
    });
    return "stale";
  });
  await wait(15);
  const fresh = lane.schedule(async () => "fresh");
  assert.strictEqual(await fresh, "fresh");
  assert.strictEqual(await stale, "fresh");
  assert.strictEqual(aborted, true);
}

async function testLanesDoNotCancelEachOther() {
  const left = FilterLoad.lane();
  const right = FilterLoad.lane();
  let leftAborted = false;
  const leftRun = left.now(async (signal) => {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(resolve, 80);
      signal.addEventListener("abort", () => {
        clearTimeout(timer);
        leftAborted = true;
        reject(abortError());
      });
    });
    return "left";
  });
  await wait(10);
  const rightRun = right.now(async () => "right");
  assert.strictEqual(await rightRun, "right");
  assert.strictEqual(await leftRun, "left");
  assert.strictEqual(leftAborted, false);
}

async function testWrapDebouncesAfterTheFirstLoad() {
  const calls = [];
  const load = FilterLoad.wrap(async (signal, farm) => {
    calls.push(farm);
    return farm;
  });
  const first = load("ALH");
  const second = load("SFR");
  const third = load("PRK");
  assert.strictEqual(await first, "PRK");
  assert.strictEqual(await second, "PRK");
  assert.strictEqual(await third, "PRK");
  assert.deepStrictEqual(calls, ["PRK"]);
}

async function testRealErrorsReject() {
  const lane = FilterLoad.lane();
  await assert.rejects(
    lane.now(async () => {
      throw new Error("nope");
    }),
    /nope/
  );
}

async function testAbortIsRecognised() {
  assert.strictEqual(FilterLoad.isAbort(abortError()), true);
  assert.strictEqual(FilterLoad.isAbort(new Error("nope")), false);
}

(async () => {
  await testBurstRunsOnlyTheLastTask();
  await testInFlightRequestIsAborted();
  await testLanesDoNotCancelEachOther();
  await testWrapDebouncesAfterTheFirstLoad();
  await testRealErrorsReject();
  await testAbortIsRecognised();
  console.log("filter-load ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
