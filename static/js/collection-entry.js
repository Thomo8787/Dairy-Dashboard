/* Milk Collection entry, loaded by the script() macro in
   templates/milk_quality/_collection_entry.html.

   A Save either closes the dialog with a confirmation or keeps it open with the
   typed numbers and a message saying what went wrong. Each Save carries an
   entry_id. A retry of the same Save sends the same id, and the server answers
   with the first save instead of storing the loads again. */
(function (global) {
  "use strict";

  var SAVE_URL = "/milk-quality/api/collections";
  var DAY_URL = "/milk-quality/api/collections/manual";
  var LOAD_COUNT = 5;
  var METER_KEYS = ["morning", "afternoon", "evening"];
  var ATTEMPT_TIMEOUT_MS = 45000;
  var RETRY_DELAYS_MS = [2000, 5000, 10000];
  var RETRY_STATUSES = [0, 500, 502, 503, 504];

  var SIGNED_OUT =
    "You have been signed out, so this was not saved. Sign in again in a new tab, then come back and press Save. Your numbers are still here.";
  var NO_CONNECTION =
    "Could not reach the dashboard, so this may not have saved. Your numbers are still here. Press Save to try again. It will not be saved twice.";

  function newEntryId() {
    var c = global.crypto;
    if (c && typeof c.randomUUID === "function") return c.randomUUID();
    var out = "";
    for (var i = 0; i < 32; i++) out += Math.floor(Math.random() * 16).toString(16);
    return out;
  }

  function wait(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  /* One POST. Resolves to { ok, data } | { retry, message } | { error, status, data }. */
  function postOnce(fetchImpl, body, timeoutMs) {
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    var timer = controller ? setTimeout(function () { controller.abort(); }, timeoutMs) : null;
    var options = {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      credentials: "same-origin",
      cache: "no-store",
      body: JSON.stringify(body),
    };
    if (controller) options.signal = controller.signal;
    return Promise.resolve()
      .then(function () { return fetchImpl(SAVE_URL, options); })
      .then(
        function (res) {
          return res.text().then(
            function (text) { return readResponse(res, text); },
            function () { return { retry: true, message: NO_CONNECTION }; }
          );
        },
        function () { return { retry: true, message: NO_CONNECTION }; }
      )
      .then(function (outcome) {
        if (timer) clearTimeout(timer);
        return outcome;
      });
  }

  function readResponse(res, text) {
    var data = null;
    try { data = text ? JSON.parse(text) : null; } catch (_err) { data = null; }
    var url = String(res.url || "");
    if (res.status === 401 || (res.redirected && /\/login(\?|$)/.test(url))) {
      return { error: SIGNED_OUT, status: 401, data: data };
    }
    if (res.status === 403) {
      return { error: (data && data.error) || "You do not have permission to enter collections.", status: 403, data: data };
    }
    if (RETRY_STATUSES.indexOf(res.status) !== -1) {
      return {
        retry: true,
        message: (data && data.error) || "The dashboard did not answer properly, so this may not have saved. Your numbers are still here. Press Save to try again. It will not be saved twice.",
      };
    }
    if (!res.ok) {
      return { error: (data && data.error) || "Could not save (error " + res.status + "). Your numbers are still here.", status: res.status, data: data };
    }
    if (!data || typeof data.loads_saved !== "number") {
      return { retry: true, message: "The dashboard did not confirm the save. Your numbers are still here. Press Save to try again. It will not be saved twice." };
    }
    return { ok: true, data: data };
  }

  /* POST with automatic retries. Every attempt sends the same entry_id. */
  function saveCollection(body, options) {
    var opts = options || {};
    var fetchImpl = opts.fetch || global.fetch.bind(global);
    var sleep = opts.sleep || wait;
    var delays = opts.retryDelays || RETRY_DELAYS_MS;
    var timeoutMs = opts.timeoutMs || ATTEMPT_TIMEOUT_MS;
    var onRetry = opts.onRetry || function () {};
    var attempt = 0;

    function run() {
      return postOnce(fetchImpl, body, timeoutMs).then(function (outcome) {
        if (!outcome.retry) return outcome;
        if (attempt >= delays.length) return { error: outcome.message, status: 0, data: null };
        var delay = delays[attempt];
        attempt += 1;
        onRetry(attempt, delays.length);
        return sleep(delay).then(run);
      });
    }
    return run();
  }

  function isDuplicateSample(outcome) {
    return outcome && outcome.status === 400 && /already been used/i.test(outcome.error || "");
  }

  function formatTemp(value) {
    if (value == null || value === "") return "";
    var n = Number(value);
    if (Number.isNaN(n)) return "";
    return n.toFixed(2);
  }

  function todayIsoLocal() {
    var d = new Date();
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }

  function formatDisplayDate(iso) {
    if (!iso) return "";
    var parts = iso.split("-");
    if (parts.length !== 3) return iso;
    var d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  }

  function init(config) {
    var cfg = config || {};
    var doc = cfg.document || global.document;
    var fetchImpl = cfg.fetch || global.fetch.bind(global);
    var confirmImpl = cfg.confirm || function (text) { return global.confirm(text); };
    var onSaved = cfg.onSaved || function () {};
    var saveOptions = { fetch: fetchImpl, sleep: cfg.sleep, retryDelays: cfg.retryDelays, timeoutMs: cfg.timeoutMs };

    function $(id) { return doc.getElementById(id); }
    var modal = $("add-collection-modal");
    if (!modal) return null;
    var stepFarm = $("add-step-farm");
    var stepDate = $("add-step-date");
    var stepForm = $("add-collection-form");
    var saveBtn = $("add-collection-save");
    var fields = $("add-collection-fields");
    var reloadBtn = $("add-collection-reload");

    var state = {
      farmName: "",
      saving: false,
      dayLoaded: false,
      dayRequest: 0,
      entryId: null,
      entryKey: null,
    };

    function showError(text) {
      var el = $("add-collection-error");
      el.hidden = !text;
      el.textContent = text || "";
    }

    function showStatus(text) {
      var el = $("add-collection-status");
      el.hidden = !text;
      el.textContent = text || "";
    }

    function setSaving(on) {
      state.saving = on;
      saveBtn.disabled = on || !state.dayLoaded;
      saveBtn.classList[on ? "add" : "remove"]("is-syncing");
      if (on) saveBtn.setAttribute("aria-busy", "true");
      else saveBtn.removeAttribute("aria-busy");
      fields.disabled = on || !state.dayLoaded;
      $("add-collection-back").disabled = on;
      $("add-collection-cancel").disabled = on;
    }

    function setDayLoaded(loaded) {
      state.dayLoaded = loaded;
      fields.disabled = !loaded || state.saving;
      saveBtn.disabled = !loaded || state.saving;
    }

    function setMeterFieldsVisible(show) {
      modal.querySelector(".add-modal").classList[show ? "add" : "remove"]("with-meters");
    }

    function clearInputs() {
      for (var n = 1; n <= LOAD_COUNT; n++) {
        $("add-load" + n + "-vol").value = "";
        $("add-load" + n + "-temp").value = "";
        $("add-load" + n + "-sample").value = "";
      }
      METER_KEYS.forEach(function (key) { $("add-meter-" + key).value = ""; });
    }

    function fillDay(data, farm) {
      clearInputs();
      (data.loads || []).forEach(function (load, idx) {
        var n = idx + 1;
        if (n > LOAD_COUNT) return;
        $("add-load" + n + "-vol").value = load.volume_litres != null ? load.volume_litres : "";
        $("add-load" + n + "-temp").value = formatTemp(load.temp_c);
        $("add-load" + n + "-sample").value = load.sample_id || "";
      });
      if (farm === "ALH") {
        var meters = data.meters || {};
        METER_KEYS.forEach(function (key) {
          var value = meters[key];
          $("add-meter-" + key).value = value == null ? "" : value;
        });
      }
    }

    function open() {
      stepFarm.hidden = false;
      stepDate.hidden = true;
      stepForm.hidden = true;
      $("add-farm").value = "";
      state.farmName = "";
      state.entryId = null;
      state.entryKey = null;
      $("add-date").value = todayIsoLocal();
      $("add-farm-grid").querySelectorAll(".slicer-btn").forEach(function (b) { b.classList.remove("selected"); });
      showError("");
      showStatus("");
      setMeterFieldsVisible(false);
      modal.classList.add("open");
      modal.setAttribute("aria-hidden", "false");
    }

    function close() {
      if (state.saving) return;
      state.dayRequest += 1;
      modal.classList.remove("open");
      modal.setAttribute("aria-hidden", "true");
    }

    function showDateStep(farm, farmName) {
      $("add-farm").value = farm;
      state.farmName = farmName || farm;
      $("add-date-help").textContent = "Choose the collection date for " + state.farmName + ".";
      var dateInput = $("add-date");
      if (!dateInput.value) dateInput.value = todayIsoLocal();
      stepFarm.hidden = true;
      stepDate.hidden = false;
      stepForm.hidden = true;
      if (typeof dateInput.focus === "function") dateInput.focus();
      if (typeof dateInput.showPicker === "function") {
        try { dateInput.showPicker(); } catch (_err) { /* blocked outside a user gesture */ }
      }
    }

    /* The day's saved loads fill the form. Typing waits until they arrive, so a
       slow answer cannot wipe what was typed, and a Save cannot remove loads that
       were never shown. */
    function loadDay() {
      var farm = $("add-farm").value;
      var date = $("add-date").value;
      if (!farm || !date) return Promise.resolve();
      var request = ++state.dayRequest;
      setDayLoaded(false);
      reloadBtn.hidden = true;
      showError("");
      showStatus("Loading what is already saved for this day…");
      var url = DAY_URL + "?farm=" + encodeURIComponent(farm) + "&date=" + encodeURIComponent(date);
      return Promise.resolve()
        .then(function () { return fetchImpl(url, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } }); })
        .then(function (res) {
          return res.text().then(function (text) {
            var data = null;
            try { data = text ? JSON.parse(text) : null; } catch (_err) { data = null; }
            if (res.status === 401 || (res.redirected && /\/login(\?|$)/.test(String(res.url || "")))) {
              throw { shown: "You have been signed out. Sign in again in a new tab, then press Load saved loads again." };
            }
            if (!res.ok || !data || !Array.isArray(data.loads)) {
              throw { shown: (data && data.error) || "" };
            }
            return data;
          });
        })
        .then(function (data) {
          if (request !== state.dayRequest) return;
          fillDay(data, farm);
          showStatus("");
          setDayLoaded(true);
          var first = $("add-load1-vol");
          if (first && typeof first.focus === "function") first.focus();
        })
        .catch(function (err) {
          if (request !== state.dayRequest) return;
          showStatus("");
          showError(
            (err && err.shown) ||
              "Could not load what is already saved for this day. Check the connection and press Load saved loads again."
          );
          reloadBtn.hidden = false;
        });
    }

    function showTicketForm() {
      var farm = $("add-farm").value;
      var date = $("add-date").value;
      if (!farm || !date) return Promise.resolve();
      $("add-form-title").textContent =
        "Milk Collection · " + (state.farmName || farm) + " · " + formatDisplayDate(date);
      clearInputs();
      setMeterFieldsVisible(farm === "ALH");
      state.entryId = null;
      state.entryKey = null;
      stepFarm.hidden = true;
      stepDate.hidden = true;
      stepForm.hidden = false;
      return loadDay();
    }

    function readForm() {
      var farm = $("add-farm").value;
      var date = $("add-date").value;
      var loads = [];
      for (var n = 1; n <= LOAD_COUNT; n++) {
        var volume = $("add-load" + n + "-vol").value;
        var temp = $("add-load" + n + "-temp").value;
        loads.push({
          volume_litres: volume === "" ? null : Number(volume),
          temp_c: temp === "" ? null : Math.round(Number(temp) * 100) / 100,
          sample_id: $("add-load" + n + "-sample").value,
        });
      }
      if (loads.some(function (l) { return Number.isNaN(l.volume_litres) || Number.isNaN(l.temp_c); })) {
        return { error: "Volumes and temperatures must be numbers." };
      }
      if (!loads.some(function (l) { return l.volume_litres != null && l.volume_litres > 0; })) {
        return { error: "Enter at least one load with a volume greater than zero." };
      }
      var body = { farm: farm, date: date, loads: loads };
      if (farm === "ALH") {
        var meters = {};
        METER_KEYS.forEach(function (key) {
          var raw = $("add-meter-" + key).value;
          meters[key] = raw === "" ? null : Number(raw);
        });
        if (Object.keys(meters).some(function (k) { return Number.isNaN(meters[k]); })) {
          return { error: "Meter readings must be numbers." };
        }
        body.meters = meters;
      }
      return { body: body };
    }

    /* The same numbers keep the same id, so pressing Save again after an
       unclear answer cannot store them twice. Changed numbers get a new id. */
    function entryIdFor(body) {
      var key = JSON.stringify(body);
      if (state.entryId && state.entryKey === key) return state.entryId;
      state.entryId = newEntryId();
      state.entryKey = key;
      return state.entryId;
    }

    function submit() {
      if (state.saving || !state.dayLoaded) return Promise.resolve();
      showError("");
      var form = readForm();
      if (form.error) {
        showError(form.error);
        return Promise.resolve();
      }
      var body = form.body;
      body.entry_id = entryIdFor(body);
      var farmName = state.farmName || body.farm;
      setSaving(true);
      showStatus("Saving…");
      var opts = Object.assign({}, saveOptions, {
        onRetry: function (attempt, total) {
          showStatus("No answer from the dashboard yet. Trying again (" + attempt + " of " + total + ")…");
        },
      });
      return saveCollection(body, opts)
        .then(function (outcome) {
          if (isDuplicateSample(outcome)) {
            var sample = ((outcome.error || "").match(/Sample (.+) has already/) || [])[1] || "This number";
            if (!confirmImpl(sample + " has already been used. Are you sure you want to use it again?")) {
              return { cancelled: true };
            }
            var again = Object.assign({}, body, { allow_duplicate: true });
            delete again.entry_id;
            again.entry_id = entryIdFor(again);
            return saveCollection(again, opts);
          }
          return outcome;
        })
        .then(function (outcome) {
          setSaving(false);
          showStatus("");
          if (outcome.cancelled) return outcome;
          if (!outcome.ok) {
            showError(outcome.error || NO_CONNECTION);
            return outcome;
          }
          state.entryId = null;
          state.entryKey = null;
          close();
          var count = outcome.data.loads_saved || 0;
          var message =
            "Saved " + count + " load" + (count === 1 ? "" : "s") + " for " + farmName +
            " on " + formatDisplayDate(body.date) + ".";
          onSaved(outcome.data, { farm: body.farm, farmName: farmName, date: body.date, message: message });
          return outcome;
        }, function (err) {
          setSaving(false);
          showStatus("");
          showError(NO_CONNECTION);
          return { error: String(err) };
        });
    }

    $("add-collection-btn").addEventListener("click", open);
    $("add-farm-cancel").addEventListener("click", close);
    $("add-date-cancel").addEventListener("click", close);
    $("add-collection-cancel").addEventListener("click", close);
    $("add-date-back").addEventListener("click", function () {
      stepDate.hidden = true;
      stepFarm.hidden = false;
      stepForm.hidden = true;
    });
    $("add-collection-back").addEventListener("click", function () {
      if (state.saving) return;
      state.dayRequest += 1;
      stepForm.hidden = true;
      stepDate.hidden = false;
      stepFarm.hidden = true;
      showError("");
      showStatus("");
    });
    $("add-date-continue").addEventListener("click", function () {
      var dateInput = $("add-date");
      if (!dateInput.value) {
        if (typeof dateInput.reportValidity === "function") dateInput.reportValidity();
        return;
      }
      showTicketForm();
    });
    reloadBtn.addEventListener("click", function () { loadDay(); });
    modal.addEventListener("click", function (e) {
      if (e.target === modal) close();
    });
    $("add-farm-grid").addEventListener("click", function (e) {
      var btn = e.target && e.target.closest ? e.target.closest(".slicer-btn") : null;
      if (!btn) return;
      $("add-farm-grid").querySelectorAll(".slicer-btn").forEach(function (b) {
        b.classList[b === btn ? "add" : "remove"]("selected");
      });
      showDateStep(btn.dataset.value, btn.dataset.name);
    });
    $("add-date").addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        $("add-date-continue").click();
      }
    });
    stepForm.addEventListener("submit", function (e) {
      e.preventDefault();
      submit();
    });
    if (global.addEventListener) {
      global.addEventListener("beforeunload", function (e) {
        if (!state.saving) return;
        e.preventDefault();
        e.returnValue = "";
      });
    }

    return { open: open, close: close, submit: submit, loadDay: loadDay, showTicketForm: showTicketForm, state: state };
  }

  global.CollectionEntry = {
    init: init,
    saveCollection: saveCollection,
    readResponse: readResponse,
  };
})(window);
