(function () {
  var page = document.querySelector(".ad-page");
  if (!page) return;

  var form = document.getElementById("adDayForm");
  var viewInput = document.getElementById("adView");
  var tabs = Array.prototype.slice.call(document.querySelectorAll("[data-ad-tab]"));
  var panels = Array.prototype.slice.call(document.querySelectorAll("[data-ad-panel]"));

  function pinSheets() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-ad-sheet-end]"), function (box) {
      if (box.getAttribute("data-ad-pinned") === "1" || box.offsetWidth === 0) return;
      var table = box.querySelector("table");
      var label = box.querySelector("thead .ad-sheet-label");
      if (table) table.style.marginRight = "";
      box.scrollLeft = box.scrollWidth;
      if (table && label) {
        var edge = label.getBoundingClientRect().right;
        var pad = 0;
        Array.prototype.forEach.call(box.querySelectorAll("thead th.ad-sheet-day"), function (cell) {
          var rect = cell.getBoundingClientRect();
          if (rect.left < edge - 0.5 && rect.right > edge + 0.5) {
            pad = Math.ceil(rect.right - edge);
          }
        });
        if (pad > 1) {
          table.style.marginRight = pad + "px";
          box.scrollLeft = box.scrollWidth;
        }
      }
      box.setAttribute("data-ad-pinned", "1");
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-ad-sheet-bottom]"), function (box) {
      if (box.getAttribute("data-ad-pinned") === "1" || box.offsetWidth === 0) return;
      box.scrollTop = box.scrollHeight;
      box.setAttribute("data-ad-pinned", "1");
    });
  }

  function show(view) {
    tabs.forEach(function (tab) {
      var on = tab.getAttribute("data-ad-tab") === view;
      tab.classList.toggle("is-active", on);
      tab.setAttribute("aria-selected", on ? "true" : "false");
    });
    panels.forEach(function (panel) {
      panel.classList.toggle("is-active", panel.getAttribute("data-ad-panel") === view);
    });
    page.classList.toggle("is-photos", view === "photos");
    if (viewInput) viewInput.value = view;
    pinSheets();
    wireKeyboardOrder(view);
  }

  function wireKeyboardOrder(view) {
    if (!form) return;
    Array.prototype.forEach.call(form.querySelectorAll("input, select, textarea, button, a"), function (control) {
      if (control.type === "hidden") return;
      control.tabIndex = -1;
    });
    var rootId = view === "feeds" ? "ad-entry-feeds" : "ad-entry-readings";
    var root = document.getElementById(rootId);
    if (!root || view === "photos") return;
    var inputs = root.querySelectorAll(view === "feeds" ? ".field-input" : ".ad-today-slot .field-input");
    Array.prototype.forEach.call(inputs, function (input, index) {
      input.tabIndex = index + 1;
      input.enterKeyHint = index === inputs.length - 1 ? "done" : "next";
    });
    var save = root.querySelector(".ad-save");
    if (save) save.tabIndex = inputs.length + 1;
  }

  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      show(tab.getAttribute("data-ad-tab"));
    });
  });

  pinSheets();
  var activeTab = document.querySelector(".ad-page [data-ad-tab].is-active");
  wireKeyboardOrder(activeTab ? activeTab.getAttribute("data-ad-tab") : "readings");
  window.addEventListener("resize", function () {
    Array.prototype.forEach.call(document.querySelectorAll("[data-ad-sheet-end], [data-ad-sheet-bottom]"), function (box) {
      box.removeAttribute("data-ad-pinned");
      var table = box.querySelector("table");
      if (table) table.style.marginRight = "";
    });
    pinSheets();
  });

  function formIsDirty() {
    return Boolean(form) && form.dataset.dirty === "1";
  }

  var queue = window.AdReadingsQueue;
  var entryDate = page.getAttribute("data-entry-date") || "";
  var saving = false;
  var photoStore = null;
  if (queue && queue.openPhotoStore) {
    try {
      photoStore = queue.openPhotoStore();
    } catch (_error) {
      photoStore = null;
    }
  }

  function readingTile(node) {
    return node && node.closest ? node.closest(".ad-reading") : null;
  }

  function photoStillNeeded(tile) {
    return Boolean(tile) && tile.getAttribute("data-photo-required") === "1" && tile.getAttribute("data-photo-have") !== "1";
  }

  function paintLimit(input) {
    if (!input) return;
    var tile = readingTile(input);
    var needsPhoto = photoStillNeeded(tile);
    var out = needsPhoto;
    if (queue && input.hasAttribute("data-calc")) {
      out = needsPhoto || queue.readingIsOutOfRange({
        value: input.value,
        yesterday: input.getAttribute("data-yesterday") || "",
        hasPrevious: input.getAttribute("data-has-previous") === "1",
        calc: input.getAttribute("data-calc") || "",
        low: input.getAttribute("data-low") || "",
        high: input.getAttribute("data-high") || "",
      });
    }
    input.classList.toggle("is-out-of-range", out);
  }

  function paintLimits() {
    if (!form) return;
    Array.prototype.forEach.call(form.querySelectorAll(".ad-reading .field-input"), paintLimit);
  }

  function showStatus(state, detail) {
    if (!queue) return;
    var text = state === "saved" ? queue.SAVED_TEXT : queue.PENDING_TEXT;
    Array.prototype.forEach.call(document.querySelectorAll("[data-ad-save-status]"), function (el) {
      el.textContent = text;
      el.classList.toggle("is-saved", state === "saved");
      el.classList.toggle("is-pending", state !== "saved");
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-ad-save-detail]"), function (el) {
      el.textContent = detail || "";
    });
  }

  function collectFields(target) {
    var fields = {};
    Array.prototype.forEach.call(target.elements, function (el) {
      if (!el.name || el.disabled) return;
      if (el.type === "file" || el.type === "submit" || el.type === "button") return;
      fields[el.name] = el.value;
    });
    return fields;
  }

  function readCapturedFile(file, name) {
    return new Promise(function (resolve) {
      if (!file || !file.size) {
        resolve(null);
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        var buffer = reader.result;
        if (!buffer || !buffer.byteLength) {
          resolve(null);
          return;
        }
        resolve({
          name: name,
          filename: file.name || "photo",
          type: file.type || "application/octet-stream",
          blob: new Blob([buffer], { type: file.type || "application/octet-stream" }),
        });
      };
      reader.onerror = function () { resolve(null); };
      reader.readAsArrayBuffer(file);
    });
  }

  function collectPhotos(target, previous) {
    var files = {};
    Array.prototype.forEach.call(target.querySelectorAll('input[type="file"]'), function (input) {
      var file = input.files && input.files[0];
      if (file && file.size) files[input.name] = file;
    });
    var listed = queue && queue.listPhotos ? queue.listPhotos(photoStore, entryDate) : Promise.resolve([]);
    return listed.then(function (stored) {
      var kept = {};
      (previous || []).forEach(function (photo) {
        if (photo && photo.name && (photo.data || photo.blob || photo.buffer)) kept[photo.name] = photo;
      });
      (stored || []).forEach(function (photo) {
        if (photo && photo.name) kept[photo.name] = photo;
      });
      var reads = Object.keys(files).filter(function (name) { return !kept[name]; }).map(function (name) {
        return readCapturedFile(files[name], name).then(function (photo) {
          if (photo) kept[name] = photo;
        });
      });
      return Promise.all(reads).then(function () {
        var failed = false;
        Array.prototype.forEach.call(target.querySelectorAll('input[type="file"]'), function (input) {
          var tile = readingTile(input);
          if (!tile || tile.getAttribute("data-photo-required") !== "1") return;
          if (!kept[input.name]) failed = true;
        });
        return { photos: Object.keys(kept).map(function (name) { return kept[name]; }), failed: failed };
      });
    });
  }

  function currentRecord() {
    if (!queue) return null;
    return queue.readAll(localStorage)[entryDate] || null;
  }

  function readingsSaveButton() {
    var root = document.getElementById("ad-entry-readings");
    return root ? root.querySelector(".ad-save") : null;
  }

  function hidePhotoPrompt(tile) {
    if (!tile) return;
    var prompt = tile.querySelector("[data-photo-prompt]");
    var warn = tile.querySelector("[data-photo-warn]");
    if (prompt) prompt.hidden = true;
    if (warn) warn.hidden = true;
  }

  function showPhotoRequired(tile) {
    if (!tile) return;
    var prompt = tile.querySelector("[data-photo-prompt]");
    var warn = tile.querySelector("[data-photo-warn]");
    if (prompt) prompt.hidden = false;
    if (warn) {
      warn.hidden = false;
      warn.textContent = "Photo required today";
    }
    if (prompt && prompt.scrollIntoView) prompt.scrollIntoView({ block: "nearest" });
  }

  function updateSaveLock() {
    var save = readingsSaveButton();
    if (!save) return;
    var waiting = Array.prototype.some.call(
      document.querySelectorAll("#ad-entry-readings [data-photo-required]"),
      function (tile) { return tile.getAttribute("data-photo-have") !== "1"; }
    );
    save.disabled = waiting;
  }

  function markPhotoKept(tile) {
    if (!tile) return;
    tile.setAttribute("data-photo-have", "1");
    hidePhotoPrompt(tile);
    var reading = tile.querySelector(".ad-today-slot .field-input");
    if (reading) paintLimit(reading);
    updateSaveLock();
  }

  function readingFigureMissing(input) {
    return Boolean(input) && String(input.value || "").trim() === "";
  }

  function focusReading(input) {
    if (!input || !input.focus) return;
    input.focus();
    var tile = readingTile(input);
    var target = tile || input;
    if (target.scrollIntoView) target.scrollIntoView({ block: "nearest" });
  }

  // After the camera's OK, leave this reading for the next one further down
  // that still needs a figure. Filled readings in between are skipped. When
  // nothing further down needs a figure, stay on this reading.
  function advanceAfterPhoto(tile) {
    if (!tile) return;
    var active = document.activeElement;
    if (active && active !== document.body && readingTile(active) !== tile) return;
    var root = document.getElementById("ad-entry-readings");
    if (!root) return;
    var current = tile.querySelector(".ad-today-slot .field-input");
    var inputs = Array.prototype.slice.call(root.querySelectorAll(".ad-today-slot .field-input"));
    var start = current ? inputs.indexOf(current) : -1;
    var index;
    for (index = start + 1; index < inputs.length; index += 1) {
      if (readingFigureMissing(inputs[index])) {
        focusReading(inputs[index]);
        return;
      }
    }
    if (current && active !== current) focusReading(current);
  }

  function confirmPhoto(input) {
    var file = input.files && input.files[0];
    if (!file) return;
    var tile = readingTile(input);
    if (!tile || tile.getAttribute("data-photo-required") !== "1") return;
    // The camera's OK only counts once the bytes are on this phone. Save stays
    // locked until then, and nothing is uploaded from here.
    tile.removeAttribute("data-photo-have");
    updateSaveLock();
    readCapturedFile(file, input.name).then(function (photo) {
      if (!photo || !queue || !queue.keepPhoto) {
        showStatus("pending", queue ? queue.PHOTO_DETAIL : "");
        return null;
      }
      return queue.keepPhoto(photoStore, entryDate, photo).then(function (kept) {
        if (kept) {
          markPhotoKept(tile);
          advanceAfterPhoto(tile);
          return;
        }
        return queue.listPhotos(photoStore, entryDate).then(function (rows) {
          var still = (rows || []).some(function (row) { return row && row.name === input.name; });
          if (still) {
            markPhotoKept(tile);
            advanceAfterPhoto(tile);
          } else showStatus("pending", queue.PHOTO_DETAIL);
        });
      });
    });
  }

  function applyOutcome(outcome) {
    if (!outcome) return;
    if (outcome.state === "saved") {
      form.dataset.dirty = "";
      page.setAttribute("data-has-entry", "1");
      if (outcome.updatedAt) page.setAttribute("data-server-updated-at", outcome.updatedAt);
      var savedDetail = outcome.photoError ? "The photo was not saved. " + outcome.photoError : "";
      showStatus("saved", savedDetail);
      if (outcome.photoError) {
        Array.prototype.forEach.call(document.querySelectorAll("#ad-entry-readings [data-photo-required]"), function (tile) {
          var input = tile.querySelector(".ad-photo-input");
          var kept = input && input.files && input.files[0];
          if (kept) return;
          tile.removeAttribute("data-photo-have");
          var prompt = tile.querySelector("[data-photo-prompt]");
          if (prompt) prompt.hidden = false;
          var reading = tile.querySelector(".ad-today-slot .field-input");
          if (reading) paintLimit(reading);
        });
        updateSaveLock();
      }
      return;
    }
    if (outcome.state === "stale") {
      window.location.reload();
      return;
    }
    showStatus("pending", outcome.detail || (queue && queue.QUEUED_DETAIL) || "");
  }

  function postCurrent(fields, photos, baseUpdatedAt, photoNote, queuedAt) {
    saving = true;
    return queue.saveAttempt({
      storage: localStorage,
      fetch: window.fetch.bind(window),
      action: form.getAttribute("action") || "/ad",
      entryDate: entryDate,
      fields: fields,
      photos: photos,
      baseUpdatedAt: baseUpdatedAt,
      photoNote: photoNote || "",
      photoStore: photoStore,
      queuedAt: queuedAt,
    }).then(function (outcome) {
      saving = false;
      if (outcome.state === "saved") {
        if (outcome.updatedAt) page.setAttribute("data-server-updated-at", outcome.updatedAt);
        page.setAttribute("data-has-entry", "1");
        if (form.dataset.dirty === "1") {
          showStatus("pending", "");
          return outcome;
        }
      }
      if (outcome.state === "saved" && photoNote && !outcome.photoError) {
        outcome.photoError = photoNote;
      }
      applyOutcome(outcome);
      return outcome;
    }, function () {
      saving = false;
      showStatus("pending", photoNote || queue.QUEUED_DETAIL);
    });
  }

  function flushQueue() {
    if (!queue || saving) return Promise.resolve();
    var serverUpdatedAt = page.getAttribute("data-server-updated-at") || "";
    var record = currentRecord();
    if (record && queue.serverReplacedQueue(record, serverUpdatedAt)) {
      queue.removeDay(localStorage, entryDate);
      record = null;
      if (page.getAttribute("data-has-entry") === "1") showStatus("saved", "");
    }
    var skip = {};
    if (form && form.dataset.dirty === "1") skip[entryDate] = true;
    return queue.flush({
      storage: localStorage,
      fetch: window.fetch.bind(window),
      action: (form && form.getAttribute("action")) || "/ad",
      photoStore: photoStore,
      skip: skip,
    }).then(function (results) {
      results.forEach(function (result) {
        if (result.entryDate !== entryDate) return;
        if (form.dataset.dirty === "1") return;
        applyOutcome(result);
      });
    });
  }

  function restoreQueued() {
    if (!queue || !form) return;
    var serverUpdatedAt = page.getAttribute("data-server-updated-at") || "";
    var record = currentRecord();
    if (!record) return;
    if (queue.serverReplacedQueue(record, serverUpdatedAt)) {
      queue.removeDay(localStorage, entryDate);
      return;
    }
    form.dataset.restoring = "1";
    var fields = record.fields || {};
    Array.prototype.forEach.call(form.elements, function (el) {
      if (!el.name || el.type === "file") return;
      if (Object.prototype.hasOwnProperty.call(fields, el.name)) el.value = fields[el.name];
    });
    form.dataset.restoring = "";
    form.dataset.dirty = "";
    paintLimits();
    showStatus("pending", record.photoNote || queue.QUEUED_DETAIL);
  }

  if (form) {
    form.addEventListener("input", function (event) {
      if (form.dataset.restoring === "1") return;
      form.dataset.dirty = "1";
      if (event.target && event.target.classList && event.target.classList.contains("field-input")) {
        paintLimit(event.target);
      }
      showStatus("pending", "");
    });
    form.addEventListener("change", function (event) {
      if (form.dataset.restoring === "1") return;
      form.dataset.dirty = "1";
      if (event.target && event.target.classList && event.target.classList.contains("field-input")) {
        paintLimit(event.target);
      }
      showStatus("pending", "");
    });
    form.addEventListener("submit", function (event) {
      var readingsSave = readingsSaveButton();
      if (readingsSave && readingsSave.disabled && event.submitter === readingsSave) {
        event.preventDefault();
        return;
      }
      if (!queue) return;
      event.preventDefault();
      var previous = currentRecord();
      var fields = collectFields(form);
      var baseUpdatedAt = page.getAttribute("data-server-updated-at") || "";
      var queuedAt = new Date().toISOString();
      saving = true;
      showStatus("pending", "");
      form.dataset.dirty = "";
      try {
        queue.enqueue(localStorage, entryDate, {
          queuedAt: queuedAt,
          baseUpdatedAt: baseUpdatedAt,
          fields: fields,
          photos: (previous && previous.photos) || [],
        });
      } catch (_error) {
        showStatus("pending", "This phone could not keep the readings.");
      }
      collectPhotos(form, previous && previous.photos).then(function (collected) {
        var note = collected.failed ? queue.PHOTO_DETAIL : "";
        if (note) showStatus("pending", note);
        return postCurrent(fields, collected.photos, baseUpdatedAt, note, queuedAt);
      }).catch(function () {
        saving = false;
        showStatus("pending", queue.QUEUED_DETAIL);
      });
    });
  }

  function applyKeptNames(names) {
    Array.prototype.forEach.call(document.querySelectorAll("#ad-entry-readings [data-photo-required]"), function (tile) {
      var input = tile.querySelector(".ad-photo-input");
      if (!input || !names[input.name]) return;
      markPhotoKept(tile);
    });
  }

  function noteQueuedPhotos() {
    var record = currentRecord();
    var names = {};
    if (record && record.photos) {
      record.photos.forEach(function (photo) {
        if (photo && photo.name && (photo.data || photo.blob || photo.buffer)) names[photo.name] = true;
      });
    }
    applyKeptNames(names);
  }

  function noteStoredPhotos() {
    if (!queue || !queue.listPhotos) return;
    queue.listPhotos(photoStore, entryDate).then(function (photos) {
      var names = {};
      (photos || []).forEach(function (photo) {
        if (photo && photo.name && (photo.data || photo.blob || photo.buffer)) names[photo.name] = true;
      });
      applyKeptNames(names);
    });
  }

  paintLimits();
  updateSaveLock();
  restoreQueued();
  noteQueuedPhotos();
  noteStoredPhotos();
  flushQueue();
  window.addEventListener("online", function () {
    flushQueue();
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) flushQueue();
  });

  function confirmLeave(event) {
    if (formIsDirty() && !window.confirm("This day has unsaved changes. Leave without saving?")) {
      event.preventDefault();
    }
  }

  Array.prototype.forEach.call(document.querySelectorAll("a.ad-date-link"), function (link) {
    link.addEventListener("click", confirmLeave);
  });

  var dateInput = document.getElementById("adDate");
  if (dateInput) {
    dateInput.addEventListener("change", function () {
      if (!dateInput.value) return;
      if (formIsDirty() && !window.confirm("This day has unsaved changes. Leave without saving?")) {
        dateInput.value = dateInput.getAttribute("data-current") || dateInput.value;
        return;
      }
      var url = new URL(window.location.href);
      url.searchParams.set("date", dateInput.value);
      if (viewInput) url.searchParams.set("view", viewInput.value || "readings");
      window.location = url.toString();
    });
  }

  var filter = document.getElementById("adMeterFilter");
  if (filter) {
    filter.addEventListener("input", function () {
      var query = filter.value.trim().toLowerCase();
      Array.prototype.forEach.call(document.querySelectorAll("[data-ad-meter]"), function (row) {
        var haystack = row.getAttribute("data-ad-meter") || "";
        row.hidden = Boolean(query) && haystack.indexOf(query) === -1;
      });
      Array.prototype.forEach.call(document.querySelectorAll(".ad-schedule .ad-group"), function (group) {
        var rows = group.querySelectorAll("[data-ad-meter]");
        var visible = Array.prototype.some.call(rows, function (row) { return !row.hidden; });
        group.hidden = Boolean(query) && !visible;
      });
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll(".ad-photo-input"), function (input) {
    input.addEventListener("change", function () {
      confirmPhoto(input);
    });
  });

  var readingsRoot = document.getElementById("ad-entry-readings");
  if (readingsRoot) {
    readingsRoot.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || event.isComposing) return;
      var input = event.target;
      if (!input || !input.classList || !input.classList.contains("field-input")) return;
      if (!input.closest(".ad-today-slot")) return;
      event.preventDefault();
      var tile = readingTile(input);
      var filled = String(input.value || "").trim() !== "";
      if (filled && photoStillNeeded(tile)) {
        showPhotoRequired(tile);
        return;
      }
      var inputs = Array.prototype.slice.call(readingsRoot.querySelectorAll(".ad-today-slot .field-input"));
      var next = inputs[inputs.indexOf(input) + 1];
      if (next) {
        next.focus();
        return;
      }
      var save = readingsSaveButton();
      if (save && !save.disabled) save.focus();
    });
  }
})();
