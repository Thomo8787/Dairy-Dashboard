"use strict";

const assert = require("assert");
const queue = require("../static/js/ad-queue.js");

function memoryStorage(limit) {
  const data = {};
  return {
    getItem(key) {
      return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
    },
    setItem(key, value) {
      if (limit && String(value).length > limit) {
        const error = new Error("quota");
        error.name = "QuotaExceededError";
        throw error;
      }
      data[key] = String(value);
    },
    removeItem(key) {
      delete data[key];
    },
  };
}

function formFields(body) {
  const map = {};
  body.forEach((value, key) => {
    map[key] = String(value);
  });
  return map;
}

function savedResponse() {
  return Promise.resolve({
    ok: true,
    status: 200,
    json() {
      return Promise.resolve({
        status: "saved",
        saved: true,
        message: queue.SAVED_TEXT,
        updated_at: "2026-12-11T12:00:00.000000Z",
        photo_error: "",
      });
    },
  });
}

const storage = memoryStorage();
let calls = 0;
const fields = {
  action: "save-day",
  entry_date: "2026-12-10",
  view: "readings",
  ch4: "54.1",
};

function fakeFetch(_url, init) {
  calls += 1;
  if (calls === 1) return Promise.reject(new TypeError("Failed to fetch"));
  return savedResponse().then((response) => {
    response.postedBody = init.body;
    return response;
  });
}

queue
  .saveAttempt({
    storage,
    fetch: fakeFetch,
    action: "/ad",
    entryDate: "2026-12-10",
    fields,
    photos: [],
    baseUpdatedAt: "2026-12-10T07:00:00.000000Z",
    queuedAt: "2026-12-11T10:00:00.000Z",
  })
  .then((first) => {
    assert.strictEqual(first.state, "pending");
    assert.notStrictEqual(first.detail, queue.SAVED_TEXT);
    assert.ok(first.detail.indexOf("not saved") === -1 || first.detail.length > 0);
    const stored = queue.readAll(storage)["2026-12-10"];
    assert.strictEqual(stored.fields.ch4, "54.1");
    assert.strictEqual(stored.queuedAt, "2026-12-11T10:00:00.000Z");
    assert.strictEqual(stored.baseUpdatedAt, "2026-12-10T07:00:00.000000Z");
    assert.strictEqual(queue.readAll(storage)["2026-12-10"].fields.ch4, "54.1");

    queue.enqueue(storage, "2026-12-10", {
      queuedAt: "2026-12-11T10:05:00.000Z",
      baseUpdatedAt: "2026-12-10T07:00:00.000000Z",
      fields: Object.assign({}, fields, { ch4: "61" }),
      photos: [],
    });
    assert.strictEqual(queue.readAll(storage)["2026-12-10"].fields.ch4, "61");
    queue.enqueue(storage, "2026-12-10", {
      queuedAt: "2026-12-11T10:00:00.000Z",
      baseUpdatedAt: "2026-12-10T07:00:00.000000Z",
      fields,
      photos: [],
    });

    return queue.flush({ storage, fetch: fakeFetch, action: "/ad" });
  })
  .then((results) => {
    assert.strictEqual(calls, 2);
    assert.strictEqual(results.length, 1);
    assert.strictEqual(results[0].state, "saved");
    assert.strictEqual(queue.readAll(storage)["2026-12-10"], undefined);
    const posted = formFields(results[0].posted);
    assert.strictEqual(posted.ch4, "54.1");
    assert.strictEqual(posted.queued_at, "2026-12-11T10:00:00.000Z");
    assert.strictEqual(posted.base_updated_at, "2026-12-10T07:00:00.000000Z");
    assert.strictEqual(posted.client_save, "1");
    assert.strictEqual(posted.entry_date, "2026-12-10");

    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "34",
        calc: "round",
        low: "35",
        high: "40",
        hasPrevious: true,
        yesterday: "",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "35",
        calc: "round",
        low: "35",
        high: "40",
        hasPrevious: true,
        yesterday: "",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "40",
        calc: "round",
        low: "35",
        high: "40",
        hasPrevious: true,
        yesterday: "",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "41",
        calc: "round",
        low: "35",
        high: "40",
        hasPrevious: true,
        yesterday: "",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "100",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "90",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "95",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "90",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "10",
        calc: "round",
        low: "12",
        high: "",
        hasPrevious: false,
        yesterday: "",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "20",
        calc: "round",
        low: "12",
        high: "",
        hasPrevious: false,
        yesterday: "",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "",
        calc: "round",
        low: "35",
        high: "40",
        hasPrevious: true,
        yesterday: "36",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "5115",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "5116",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "5",
        calc: "delta",
        low: "",
        high: "25",
        hasPrevious: true,
        yesterday: "5116",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "5116",
        calc: "delta",
        low: "",
        high: "25",
        hasPrevious: true,
        yesterday: "5116",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "5120",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "5116",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "5122",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "5116",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "5116",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "0",
        calc: "delta",
        low: "",
        high: "25",
        hasPrevious: true,
        yesterday: "5116",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "249999",
        calc: "delta",
        low: "",
        high: "12000",
        hasPrevious: true,
        yesterday: "250000",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "91",
        calc: "delta",
        low: "5",
        high: "20",
        hasPrevious: true,
        yesterday: "90",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "4",
        calc: "delta",
        low: "",
        high: "5",
        hasPrevious: true,
        yesterday: "",
      }),
      false,
    );

    const tight = memoryStorage(800);
    const storedPhotos = queue.enqueue(tight, "2026-12-10", {
      queuedAt: "2026-12-11T10:00:00.000Z",
      baseUpdatedAt: "",
      fields,
      photos: [{ name: "photo_ch4", filename: "ch4.jpg", type: "image/jpeg", data: "A".repeat(2000) }],
    });
    assert.strictEqual(storedPhotos.photosKept, false);
    assert.strictEqual(storedPhotos.record.photos.length, 0);
    assert.strictEqual(storedPhotos.record.fields.ch4, "54.1");
    assert.strictEqual(storedPhotos.record.photoNote, queue.PHOTO_DETAIL);
    assert.ok(queue.PHOTO_DETAIL.indexOf("photo") !== -1);
    assert.ok(queue.PENDING_TEXT.indexOf("not saved yet") !== -1);
    assert.strictEqual(queue.SAVED_TEXT, "These readings are saved.");

    const replaced = queue.readAll(tight)["2026-12-10"];
    assert.strictEqual(queue.serverReplacedQueue(replaced, "2026-12-11T12:00:00.000000Z"), true);
    assert.strictEqual(queue.serverReplacedQueue(replaced, ""), false);
  })
  .catch((error) => {
    console.error(error);
    process.exit(1);
  });
