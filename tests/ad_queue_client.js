"use strict";

const assert = require("assert");
const queue = require("../static/js/ad-queue.js");

function memoryPhotoStore() {
  const rows = [];
  return {
    putAll(_entryDate, photos) {
      (photos || []).forEach((photo) => {
        const index = rows.findIndex((row) => row.id === photo.id);
        if (index >= 0) rows[index] = photo;
        else rows.push(photo);
      });
      return Promise.resolve();
    },
    list(entryDate) {
      return Promise.resolve(rows.filter((row) => row.entryDate === entryDate));
    },
    removeDay(entryDate) {
      for (let index = rows.length - 1; index >= 0; index -= 1) {
        if (rows[index].entryDate === entryDate) rows.splice(index, 1);
      }
      return Promise.resolve();
    },
  };
}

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
    // Slurry meter has no high or low. Below yesterday is red. Equal or above stays plain.
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "27051",
        calc: "delta",
        low: "",
        high: "",
        hasPrevious: true,
        yesterday: "27052",
      }),
      true,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "27052",
        calc: "delta",
        low: "",
        high: "",
        hasPrevious: true,
        yesterday: "27052",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "27080",
        calc: "delta",
        low: "",
        high: "",
        hasPrevious: true,
        yesterday: "27052",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "",
        calc: "delta",
        low: "",
        high: "",
        hasPrevious: true,
        yesterday: "27052",
      }),
      false,
    );
    assert.strictEqual(
      queue.readingIsOutOfRange({
        value: "100",
        calc: "delta",
        low: "",
        high: "",
        hasPrevious: false,
        yesterday: "",
      }),
      false,
    );

    const payload = "A".repeat(2000);
    const photo = { name: "photo_ch4", filename: "ch4.jpg", type: "image/jpeg", data: payload };
    const tight = memoryStorage(800);
    const store = memoryPhotoStore();
    assert.strictEqual(queue.openPhotoStore(), null);
    return queue.keepPhoto(store, "2026-12-10", photo).then((keptOnPhone) => {
      assert.strictEqual(keptOnPhone, true);
      const storedPhotos = queue.enqueue(tight, "2026-12-10", {
        queuedAt: "2026-12-11T10:00:00.000Z",
        baseUpdatedAt: "",
        fields,
        photos: [photo],
      });
      assert.strictEqual(storedPhotos.photosKept, true);
      assert.strictEqual(storedPhotos.record.fields.ch4, "54.1");
      assert.strictEqual(storedPhotos.record.photoNote, "");
      const savedOnPhone = queue.readAll(tight)["2026-12-10"];
      assert.strictEqual(savedOnPhone.photos.length, 1);
      assert.strictEqual(savedOnPhone.photos[0].name, "photo_ch4");
      assert.strictEqual(savedOnPhone.photos[0].data, undefined);
      assert.strictEqual(JSON.stringify(savedOnPhone).includes(payload), false);
      assert.ok(queue.PHOTO_DETAIL.indexOf("photo") !== -1);
      assert.ok(queue.PENDING_TEXT.indexOf("not saved yet") !== -1);
      assert.strictEqual(queue.SAVED_TEXT, "These readings are saved.");
      assert.strictEqual(queue.serverReplacedQueue(savedOnPhone, "2026-12-11T12:00:00.000000Z"), true);
      assert.strictEqual(queue.serverReplacedQueue(savedOnPhone, ""), false);
      return queue.listPhotos(store, "2026-12-10");
    }).then((listed) => {
      assert.strictEqual(listed.length, 1);
      assert.strictEqual(listed[0].data, payload);

      const offlineStore = memoryPhotoStore();
      const offlineBox = memoryStorage();
      const offlinePhoto = {
        name: "photo_ch4",
        filename: "ch4.jpg",
        type: "image/jpeg",
        data: btoa("meter-photo"),
      };
      return queue.keepPhoto(offlineStore, "2026-12-10", offlinePhoto).then((keptOffline) => {
        assert.strictEqual(keptOffline, true);
        return queue.saveAttempt({
          storage: offlineBox,
          photoStore: offlineStore,
          fetch: () => Promise.reject(new TypeError("Failed to fetch")),
          action: "/ad",
          entryDate: "2026-12-10",
          fields,
          photos: [offlinePhoto],
          baseUpdatedAt: "",
          queuedAt: "2026-12-11T10:00:00.000Z",
        });
      }).then((offline) => {
        assert.strictEqual(offline.state, "pending");
        assert.strictEqual(offline.detail, queue.QUEUED_DETAIL);
        assert.notStrictEqual(offline.detail, queue.PHOTO_DETAIL);
        assert.strictEqual(JSON.stringify(queue.readAll(offlineBox)).includes(offlinePhoto.data), false);
        return queue.listPhotos(offlineStore, "2026-12-10");
      }).then((stillThere) => {
        assert.strictEqual(stillThere.length, 1);
        assert.strictEqual(stillThere[0].data, offlinePhoto.data);
        return queue.flush({
          storage: offlineBox,
          photoStore: offlineStore,
          fetch: (_url, init) => savedResponse().then((response) => {
            response.postedBody = init.body;
            return response;
          }),
          action: "/ad",
        });
      }).then((results) => {
        assert.strictEqual(results.length, 1);
        assert.strictEqual(results[0].state, "saved");
        assert.strictEqual(results[0].detail, "");
        const posted = results[0].posted.get("photo_ch4");
        assert.ok(posted);
        return posted.arrayBuffer().then((buf) => {
          assert.strictEqual(Buffer.from(buf).toString(), "meter-photo");
          assert.strictEqual(queue.readAll(offlineBox)["2026-12-10"], undefined);
          return queue.listPhotos(offlineStore, "2026-12-10");
        });
      }).then((gone) => {
        assert.strictEqual(gone.length, 0);
        const failing = {
          putAll() {
            return Promise.reject(new Error("QuotaExceededError"));
          },
          list() {
            return Promise.resolve([]);
          },
          removeDay() {
            return Promise.resolve();
          },
        };
        const broken = memoryStorage();
        return queue.keepPhoto(failing, "2026-12-10", offlinePhoto).then((notKept) => {
          assert.strictEqual(notKept, false);
          return queue.saveAttempt({
            storage: broken,
            photoStore: failing,
            fetch: () => Promise.reject(new TypeError("Failed to fetch")),
            action: "/ad",
            entryDate: "2026-12-10",
            fields,
            photos: [offlinePhoto],
            baseUpdatedAt: "",
            queuedAt: "2026-12-11T10:00:00.000Z",
          });
        }).then((failedKeep) => {
          assert.strictEqual(failedKeep.state, "pending");
          assert.strictEqual(failedKeep.detail, queue.PHOTO_DETAIL);
          const queued = queue.readAll(broken)["2026-12-10"];
          assert.strictEqual(queued.fields.ch4, "54.1");
          assert.strictEqual(queued.photos.length, 0);
          assert.strictEqual(queued.photoNote, queue.PHOTO_DETAIL);
        });
      });
    });
  })
  .catch((error) => {
    console.error(error);
    process.exit(1);
  });
