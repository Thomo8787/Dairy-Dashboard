/* Queue a failed Enter Meter Readings save on this phone and post it later.
   Readings stay in localStorage. A camera photo does not fit there, so the
   photo bytes stay in IndexedDB and go out with the readings on a later post.
   Yesterday's limits are not fetched here: the page already has them. */
(function (root) {
  var STORAGE_KEY = "dairyDashboard.adQueue";
  var SAVED_TEXT = "These readings are saved.";
  var PENDING_TEXT = "These readings are not saved yet.";
  var QUEUED_DETAIL = "They are kept on this phone and will be sent when there is a signal.";
  var PHOTO_DETAIL = "A photo could not be kept on this phone. The readings are kept and will be sent when there is a signal.";

  function readAll(storage) {
    try {
      var raw = storage.getItem(STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_error) {
      return {};
    }
  }

  function writeAll(storage, data) {
    storage.setItem(STORAGE_KEY, JSON.stringify(data));
  }

  function isQuotaError(error) {
    if (!error) return false;
    return error.name === "QuotaExceededError" || error.name === "NS_ERROR_DOM_QUOTA_REACHED" || error.code === 22;
  }

  function photoMeta(photo) {
    if (!photo || !photo.name) return null;
    return {
      name: photo.name,
      filename: photo.filename || "photo",
      type: photo.type || "application/octet-stream",
    };
  }

  function photoHasBytes(photo) {
    return Boolean(photo && (photo.blob || photo.buffer || photo.data));
  }

  function photoRow(entryDate, photo) {
    return {
      id: entryDate + ":" + photo.name,
      entryDate: entryDate,
      name: photo.name,
      filename: photo.filename || "photo",
      type: photo.type || "application/octet-stream",
      blob: photo.blob || null,
      buffer: photo.buffer || null,
      data: photo.blob || photo.buffer ? "" : (photo.data || ""),
    };
  }

  function keepPhotos(photoStore, entryDate, photos) {
    if (!photos || !photos.length) return Promise.resolve(true);
    if (!photoStore || !photoStore.putAll || !entryDate) return Promise.resolve(false);
    var rows = [];
    var index;
    for (index = 0; index < photos.length; index += 1) {
      var photo = photos[index];
      if (!photo || !photo.name || !photoHasBytes(photo)) return Promise.resolve(false);
      rows.push(photoRow(entryDate, photo));
    }
    return photoStore.putAll(entryDate, rows).then(function () {
      return true;
    }, function () {
      return false;
    });
  }

  function keepPhoto(photoStore, entryDate, photo) {
    return keepPhotos(photoStore, entryDate, photo ? [photo] : []);
  }

  function storedPhotosFor(photoStore, entryDate, record) {
    var inline = {};
    (record.photos || []).forEach(function (photo) {
      if (photo && photo.name && photoHasBytes(photo)) inline[photo.name] = photo;
    });
    function listed(rows) {
      var byName = {};
      (rows || []).forEach(function (photo) {
        if (photo && photo.name && photoHasBytes(photo)) byName[photo.name] = photo;
      });
      Object.keys(inline).forEach(function (name) {
        if (!byName[name]) byName[name] = inline[name];
      });
      return Object.keys(byName).map(function (name) { return byName[name]; });
    }
    if (!photoStore || !photoStore.list) return Promise.resolve(listed([]));
    return photoStore.list(entryDate).then(listed);
  }

  function listPhotos(photoStore, entryDate) {
    return storedPhotosFor(photoStore, entryDate, { photos: [] }).then(function (photos) {
      return photos;
    }, function () {
      return [];
    });
  }

  function forgetPhotos(photoStore, entryDate) {
    if (!photoStore || !photoStore.removeDay) return Promise.resolve();
    try {
      var pending = photoStore.removeDay(entryDate);
      if (pending && typeof pending.then === "function") {
        return pending.then(function () { return undefined; }, function () { return undefined; });
      }
    } catch (_error) {
      return Promise.resolve();
    }
    return Promise.resolve();
  }

  function enqueue(storage, entryDate, record) {
    var all = readAll(storage);
    var photos = [];
    (record.photos || []).forEach(function (photo) {
      var meta = photoMeta(photo);
      if (meta) photos.push(meta);
    });
    var stored = {
      queuedAt: record.queuedAt,
      baseUpdatedAt: record.baseUpdatedAt || "",
      fields: record.fields || {},
      photos: photos,
      photoNote: record.photoNote || "",
      blocked: false,
    };
    all[entryDate] = stored;
    try {
      writeAll(storage, all);
    } catch (error) {
      if (!isQuotaError(error)) throw error;
      stored = {
        queuedAt: stored.queuedAt,
        baseUpdatedAt: stored.baseUpdatedAt,
        fields: stored.fields,
        photos: [],
        photoNote: PHOTO_DETAIL,
        blocked: false,
      };
      all[entryDate] = stored;
      writeAll(storage, all);
    }
    var kept = !stored.photoNote;
    return {
      photosKept: kept,
      record: {
        queuedAt: stored.queuedAt,
        baseUpdatedAt: stored.baseUpdatedAt,
        fields: stored.fields,
        photos: kept ? (record.photos || []) : [],
        photoNote: stored.photoNote,
        blocked: false,
      },
    };
  }

  function removeDay(storage, entryDate) {
    var all = readAll(storage);
    if (!Object.prototype.hasOwnProperty.call(all, entryDate)) return;
    delete all[entryDate];
    writeAll(storage, all);
  }

  function markBlocked(storage, entryDate, queuedAt) {
    var all = readAll(storage);
    var current = all[entryDate];
    if (!current || current.queuedAt !== queuedAt) return;
    current.blocked = true;
    writeAll(storage, all);
  }

  function serverReplacedQueue(record, serverUpdatedAt) {
    if (!record) return false;
    return (record.baseUpdatedAt || "") !== (serverUpdatedAt || "");
  }

  function parseNumber(raw) {
    if (raw === null || raw === undefined) return null;
    var text = String(raw).trim().replace(/ /g, "");
    if (!text) return null;
    if (text.indexOf(",") !== -1 && text.indexOf(".") !== -1) {
      text = text.replace(/,/g, "");
    } else if (text.split(",").length === 2) {
      text = text.replace(",", ".");
    } else if (text.indexOf(",") !== -1) {
      text = text.replace(/,/g, "");
    }
    var value = Number(text);
    if (!isFinite(value)) return null;
    return value;
  }

  function roundHalfAwayFromZero(value) {
    var negative = value < 0;
    var abs = Math.abs(value);
    var whole = Math.floor(abs);
    var fraction = abs - whole;
    if (fraction > 0.5 || Math.abs(fraction - 0.5) < 1e-9) whole += 1;
    return negative ? -whole : whole;
  }

  function figureFor(spec) {
    var calc = spec.calc || "";
    if (calc === "round") {
      var rounded = parseNumber(spec.value);
      if (rounded === null) return null;
      return roundHalfAwayFromZero(rounded);
    }
    if (calc !== "delta") return null;
    var today = parseNumber(spec.value);
    if (today === null || today === 0) return 0;
    if (!spec.hasPrevious) return null;
    var yesterday = parseNumber(spec.yesterday);
    if (yesterday === null) yesterday = 0;
    return roundHalfAwayFromZero(today - yesterday);
  }

  function cumulativeBelowYesterday(spec) {
    // Hours, kWh, and the other running totals. Compared with the yesterday
    // value already on the page, so the box can turn red while typing offline.
    // A blank box stays plain. Other readings are left to the high and low check.
    if ((spec.calc || "") !== "delta") return false;
    var raw = spec.value == null ? "" : String(spec.value);
    if (!raw.trim()) return false;
    var today = parseNumber(raw);
    if (today === null) return true;
    var yesterday = parseNumber(spec.yesterday);
    if (yesterday === null) return false;
    return today < yesterday;
  }

  function readingIsOutOfRange(spec) {
    spec = spec || {};
    if (cumulativeBelowYesterday(spec)) return true;
    var figure = figureFor(spec);
    if (figure === null) return false;
    var high = parseNumber(spec.high);
    var low = parseNumber(spec.low);
    if (high !== null && figure > high) return true;
    if (low !== null && figure < low) return true;
    return false;
  }

  function photoBlob(photo) {
    var binary = atob(photo.data || "");
    var bytes = new Uint8Array(binary.length);
    var index;
    for (index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
    return new Blob([bytes], { type: photo.type || "application/octet-stream" });
  }

  function fileFromPhoto(photo) {
    if (!photo) return null;
    if (photo.blob) return photo.blob;
    if (photo.buffer) {
      try {
        return new Blob([photo.buffer], { type: photo.type || "application/octet-stream" });
      } catch (_error) {
        return null;
      }
    }
    if (!photo.data) return null;
    try {
      return photoBlob(photo);
    } catch (_error) {
      return null;
    }
  }

  function buildFormData(record) {
    var body = new FormData();
    var fields = record.fields || {};
    Object.keys(fields).forEach(function (key) {
      body.append(key, fields[key] == null ? "" : String(fields[key]));
    });
    body.append("client_save", "1");
    body.append("queued_at", record.queuedAt || "");
    body.append("base_updated_at", record.baseUpdatedAt || "");
    (record.photos || []).forEach(function (photo) {
      if (!photo || !photo.name) return;
      var file = fileFromPhoto(photo);
      if (!file) return;
      body.append(photo.name, file, photo.filename || "photo");
    });
    return body;
  }

  function interpretResponse(response) {
    return response.json().then(function (data) {
      var status = data && data.status;
      if (response.status === 401 || response.status === 403) status = "auth";
      if (!status) status = response.ok ? "" : "pending";
      return {
        status: status,
        message: (data && data.message) || "",
        updatedAt: (data && data.updated_at) || "",
        photoError: (data && data.photo_error) || "",
        saved: Boolean(data && data.saved),
      };
    }).catch(function () {
      return { status: response.ok ? "" : "pending", message: "", updatedAt: "", photoError: "", saved: false };
    });
  }

  function postRecord(fetchFn, action, record) {
    var body = buildFormData(record);
    return fetchFn(action, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    }).then(function (response) {
      return interpretResponse(response).then(function (result) {
        result.posted = body;
        return result;
      });
    });
  }

  function applyResult(storage, entryDate, queuedAt, result, photoStore, postedPhotos) {
    var current = readAll(storage)[entryDate];
    var same = current && current.queuedAt === queuedAt;
    if (result.status === "saved") {
      if (same) removeDay(storage, entryDate);
      var sent = postedPhotos && postedPhotos.length;
      var cleanup = sent || result.photoError ? forgetPhotos(photoStore, entryDate) : Promise.resolve();
      return cleanup.then(function () {
        return { state: "saved", updatedAt: result.updatedAt || "", photoError: result.photoError || "" };
      });
    }
    if (result.status === "stale") {
      if (same) removeDay(storage, entryDate);
      return Promise.resolve({ state: "stale" });
    }
    if (result.status === "rejected") {
      if (same) markBlocked(storage, entryDate, queuedAt);
      return Promise.resolve({ state: "rejected", message: result.message || "" });
    }
    return Promise.resolve({ state: result.status === "auth" ? "auth" : "pending" });
  }

  function detailFor(record, state, extra) {
    if (state === "saved") return extra || "";
    if (state === "rejected") return extra || "";
    if (state === "auth") return "Sign in again to send them.";
    if (record && record.photoNote) return record.photoNote;
    if (state === "pending") return QUEUED_DETAIL;
    return "";
  }

  function saveAttempt(options) {
    var queuedAt = options.queuedAt || new Date().toISOString();
    var photos = options.photos || [];
    return keepPhotos(options.photoStore, options.entryDate, photos).then(function (kept) {
      var record = {
        queuedAt: queuedAt,
        baseUpdatedAt: options.baseUpdatedAt || "",
        fields: options.fields || {},
        photos: kept ? photos : [],
        photoNote: kept ? (options.photoNote || "") : PHOTO_DETAIL,
      };
      var stored;
      try {
        stored = enqueue(options.storage, options.entryDate, record);
      } catch (_error) {
        return {
          state: "pending",
          detail: "This phone could not keep the readings.",
          queuedAt: queuedAt,
        };
      }
      var posting = {
        queuedAt: stored.record.queuedAt,
        baseUpdatedAt: stored.record.baseUpdatedAt,
        fields: stored.record.fields,
        photos: stored.photosKept ? photos : [],
        photoNote: stored.record.photoNote,
        blocked: false,
      };
      return postRecord(options.fetch, options.action, posting).then(function (result) {
        return applyResult(
          options.storage,
          options.entryDate,
          posting.queuedAt,
          result,
          options.photoStore,
          posting.photos
        ).then(function (applied) {
          if (applied.state === "saved" && posting.photoNote && !applied.photoError) {
            applied.photoError = posting.photoNote;
          }
          applied.detail = detailFor(posting, applied.state, applied.photoError || applied.message || "");
          applied.queuedAt = posting.queuedAt;
          applied.posted = result.posted;
          return applied;
        });
      }, function () {
        return {
          state: "pending",
          detail: detailFor(posting, "pending"),
          queuedAt: posting.queuedAt,
        };
      });
    });
  }

  function flush(options) {
    var dates = Object.keys(readAll(options.storage));
    var chain = Promise.resolve([]);
    dates.forEach(function (entryDate) {
      chain = chain.then(function (results) {
        var record = readAll(options.storage)[entryDate];
        if (!record || record.blocked) return results;
        if (options.skip && options.skip[entryDate]) return results;
        return storedPhotosFor(options.photoStore, entryDate, record).then(function (dayPhotos) {
          var full = {
            queuedAt: record.queuedAt,
            baseUpdatedAt: record.baseUpdatedAt,
            fields: record.fields,
            photos: dayPhotos,
            photoNote: record.photoNote,
            blocked: record.blocked,
          };
          return postRecord(options.fetch, options.action, full).then(function (result) {
            return applyResult(
              options.storage,
              entryDate,
              record.queuedAt,
              result,
              options.photoStore,
              dayPhotos
            ).then(function (applied) {
              applied.entryDate = entryDate;
              applied.detail = detailFor(record, applied.state, applied.photoError || applied.message || "");
              applied.posted = result.posted;
              results.push(applied);
              return results;
            });
          }, function () {
            results.push({
              entryDate: entryDate,
              state: "pending",
              detail: detailFor(record, "pending"),
            });
            return results;
          });
        }, function () {
          results.push({
            entryDate: entryDate,
            state: "pending",
            detail: detailFor(record, "pending"),
          });
          return results;
        });
      });
    });
    return chain;
  }

  var PHOTO_DB = "dairyDashboard.adPhotos";
  var PHOTO_OS = "photos";
  var photoDatabase = null;

  function openPhotoDatabase() {
    if (photoDatabase) return photoDatabase;
    photoDatabase = new Promise(function (resolve, reject) {
      var request;
      try {
        request = indexedDB.open(PHOTO_DB, 1);
      } catch (error) {
        reject(error);
        return;
      }
      request.onupgradeneeded = function () {
        var database = request.result;
        if (!database.objectStoreNames.contains(PHOTO_OS)) {
          database.createObjectStore(PHOTO_OS, { keyPath: "id" });
        }
      };
      request.onsuccess = function () { resolve(request.result); };
      request.onerror = function () { reject(request.error || new Error("photo store")); };
    });
    photoDatabase.catch(function () { photoDatabase = null; });
    return photoDatabase;
  }

  function withPhotoDatabase(mode, work) {
    return openPhotoDatabase().then(function (database) {
      return new Promise(function (resolve, reject) {
        var tx;
        try {
          tx = database.transaction(PHOTO_OS, mode);
        } catch (error) {
          reject(error);
          return;
        }
        var request;
        try {
          request = work(tx.objectStore(PHOTO_OS));
        } catch (error) {
          reject(error);
          return;
        }
        var rows = null;
        if (request) {
          request.onsuccess = function () { rows = request.result; };
          request.onerror = function () { reject(request.error || new Error("photo store")); };
        }
        tx.oncomplete = function () { resolve(rows); };
        tx.onerror = function () { reject(tx.error || new Error("photo store")); };
        tx.onabort = function () { reject(tx.error || new Error("photo store")); };
      });
    });
  }

  function openPhotoStore() {
    if (typeof indexedDB === "undefined" || !indexedDB) return null;
    return {
      putAll: function (_entryDate, photos) {
        return withPhotoDatabase("readwrite", function (store) {
          (photos || []).forEach(function (photo) { store.put(photo); });
          return null;
        });
      },
      list: function (entryDate) {
        return withPhotoDatabase("readonly", function (store) {
          return store.getAll();
        }).then(function (rows) {
          return (rows || []).filter(function (row) { return row && row.entryDate === entryDate; });
        });
      },
      removeDay: function (entryDate) {
        return withPhotoDatabase("readonly", function (store) {
          return store.getAll();
        }).then(function (rows) {
          var ids = (rows || []).filter(function (row) {
            return row && row.entryDate === entryDate;
          }).map(function (row) { return row.id; });
          if (!ids.length) return undefined;
          return withPhotoDatabase("readwrite", function (store) {
            ids.forEach(function (id) { store.delete(id); });
            return null;
          });
        });
      },
    };
  }

  var api = {
    STORAGE_KEY: STORAGE_KEY,
    SAVED_TEXT: SAVED_TEXT,
    PENDING_TEXT: PENDING_TEXT,
    QUEUED_DETAIL: QUEUED_DETAIL,
    PHOTO_DETAIL: PHOTO_DETAIL,
    readAll: readAll,
    enqueue: enqueue,
    removeDay: removeDay,
    serverReplacedQueue: serverReplacedQueue,
    readingIsOutOfRange: readingIsOutOfRange,
    buildFormData: buildFormData,
    saveAttempt: saveAttempt,
    flush: flush,
    keepPhoto: keepPhoto,
    listPhotos: listPhotos,
    openPhotoStore: openPhotoStore,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.AdReadingsQueue = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
