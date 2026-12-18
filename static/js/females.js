const PAGE = JSON.parse(document.getElementById("page-config").textContent);
const FIXED_COLUMNS = PAGE.mode === "embryo" ? [
  { key: "data_type", label: "", type: "mark" },
  { key: "visual_id", label: "Calf", type: "text" },
  { key: "herd_farm", label: "Farm", type: "text" },
  { key: "eartag", label: "Eartag", type: "text" },
  { key: "dob", label: "DOB", type: "date" },
  { key: "recipient_id", label: "Recipient", type: "text" },
  { key: "dam", label: "Dam", type: "text" },
  { key: "due_date", label: "Due", type: "date" },
  { key: "flush_sire", label: "Flush sire", type: "text" },
  { key: "sire_name", label: "Genomic sire", type: "text" },
] : [
  { key: "data_type", label: "", type: "mark" },
  { key: "visual_id", label: "Visual ID", type: "text" },
  { key: "on_flush", label: "On Flush", type: "tick" },
  { key: "eartag", label: "Eartag", type: "text" },
  { key: "dob", label: "Date of birth", type: "date" },
  { key: "sire_name", label: "Sire", type: "text" },
];
const SEARCH_KEYS = PAGE.mode === "embryo"
  ? ["visual_id", "eartag", "sire_name", "flush_sire", "recipient_id", "dam", "hbn", "herd_farm"]
  : ["visual_id", "eartag", "sire_name", "cow_id", "hbn"];
const COLOURS_NOTE = document.getElementById("colours-note").textContent;
const PAGE_SIZE = 100;
const sortState = { key: "customindex", dir: -1 };
let sortTouched = false;
let rows = [];
let catalog = [];
let displayedKeys = [];
let columnSeedStarted = false;
let colourRules = {};
let draftKeys = [];
let selectedAvailable = new Set();
let selectedDisplayed = new Set();
let dragKey = "";
let herdFilter = "all";
let monthList = [];
let currentPage = 1;
let renderTimer = 0;
const canFlushHeifers = PAGE.mode === "females";
let flushHeifers = new Set();
let showFlushOnly = false;
let pickMode = "";
let addArmed = false;
let setupArmed = false;
let removeArmed = false;
let picked = new Set();

function applyColumnKeys(data) {
  if (!data || !Object.prototype.hasOwnProperty.call(data, "column_keys")) return;
  const saved = data.column_keys;
  displayedKeys = Array.isArray(saved) ? saved.filter((key) => typeof key === "string") : [];
}

function localColumnKeys() {
  try {
    const raw = localStorage.getItem("genetics-female-columns");
    if (raw == null || !String(raw).trim()) return null;
    const saved = JSON.parse(raw);
    if (!Array.isArray(saved)) return null;
    const known = new Set(catalog.map((col) => col.key));
    const kept = [];
    saved.forEach((key) => {
      if (typeof key !== "string" || !known.has(key) || kept.includes(key)) return;
      const col = catalogByKey(key);
      if (!col || isDataTypeColumn(col)) return;
      kept.push(key);
    });
    if (!kept.length && saved.length) return null;
    return kept;
  } catch (err) {
    return null;
  }
}

function seedLocalColumns(localKeys) {
  if (columnSeedStarted) return;
  columnSeedStarted = true;
  fetch(PAGE.columnsUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(localKeys),
  }).then(async (res) => {
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !Object.prototype.hasOwnProperty.call(data, "column_keys")) {
      columnSeedStarted = false;
      return;
    }
    useColumnKeys(data);
    renderTraitFilters();
    renderTable();
  }).catch(() => {
    columnSeedStarted = false;
  });
}

function adoptColumns(data) {
  if (data && Array.isArray(data.column_keys)) {
    useColumnKeys(data);
    return;
  }
  const local = localColumnKeys();
  if (local) {
    useColumnKeys({ column_keys: local });
    seedLocalColumns(local);
    return;
  }
  useColumnKeys({ column_keys: null });
}

function useColumnKeys(data) {
  applyColumnKeys(data);
  displayedKeys = displayedKeys.filter((key) => {
    const col = catalogByKey(key);
    return col && !isDataTypeColumn(col);
  });
}

function applyColourRules(data) {
  if (!data || !Object.prototype.hasOwnProperty.call(data, "colour_rules")) return;
  const saved = data.colour_rules;
  colourRules = saved && typeof saved === "object" && !Array.isArray(saved) ? saved : {};
}

function numericColumns() {
  return activeColumns().filter((col) => col.type === "num");
}

function colourClass(key, value) {
  const rule = colourRules[key];
  if (!rule) return "";
  const num = Number(value);
  if (!Number.isFinite(num)) return "";
  const green = rule.green === "" || rule.green == null ? null : Number(rule.green);
  const red = rule.red === "" || rule.red == null ? null : Number(rule.red);
  const higherIsGood = rule.direction !== "low";
  if (Number.isFinite(green) && (higherIsGood ? num >= green : num <= green)) return "good";
  if (Number.isFinite(red) && (higherIsGood ? num < red : num > red)) return "bad";
  return "";
}

function catalogByKey(key) {
  return catalog.find((col) => col.key === key);
}

function isDataTypeColumn(col) {
  if (!col) return false;
  const key = String(col.key || "").toLowerCase();
  const label = String(col.label || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  return key === "genomicindicator" || key === "datatype" || label === "datatype";
}

function customIndexKey() {
  const col = catalog.find((item) => {
    const label = String(item.label || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    return item.key === "customindex" || label === "customindex";
  });
  return col ? col.key : "customindex";
}

function activeColumns() {
  const traits = displayedKeys.map((key) => {
    const col = catalogByKey(key);
    if (!col) return null;
    return { key: col.key, label: col.label, type: col.numeric ? "num" : "text" };
  }).filter(Boolean);
  return FIXED_COLUMNS.concat(traits);
}

function escapeHtml(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showMessage(text, kind) {
  const el = document.getElementById("status-message");
  el.textContent = text || "";
  el.className = "message" + (kind ? " " + kind : "");
}

function searchQuery() {
  return document.getElementById("search-input").value.trim().toLowerCase();
}

function readTraitBounds() {
  const bounds = [];
  document.querySelectorAll("#trait-filters .trait-filter-row").forEach((row) => {
    const minInput = row.querySelector('input[data-bound="min"]');
    const maxInput = row.querySelector('input[data-bound="max"]');
    const min = minInput && minInput.value !== "" ? Number(minInput.value) : null;
    const max = maxInput && maxInput.value !== "" ? Number(maxInput.value) : null;
    if (Number.isFinite(min) || Number.isFinite(max)) {
      bounds.push({
        key: minInput.dataset.key,
        min: Number.isFinite(min) ? min : null,
        max: Number.isFinite(max) ? max : null,
      });
    }
  });
  return bounds;
}

function passesTraitFilters(row, bounds) {
  return bounds.every((bound) => {
    const value = Number(row[bound.key]);
    if (!Number.isFinite(value)) return false;
    if (bound.min !== null && value < bound.min) return false;
    if (bound.max !== null && value > bound.max) return false;
    return true;
  });
}

function monthStart(date) {
  return new Date(date.getFullYear(), date.getMonth(), 1);
}

function buildMonthList(minIso, maxIso) {
  const months = [];
  let cursor = monthStart(new Date(minIso + "T00:00:00"));
  const end = monthStart(new Date(maxIso + "T00:00:00"));
  while (cursor <= end) {
    months.push(new Date(cursor));
    cursor = new Date(cursor.getFullYear(), cursor.getMonth() + 1, 1);
  }
  return months;
}

function formatMonthLabel(date) {
  const mon = date.toLocaleDateString("en-GB", { month: "short" });
  return mon + "-" + String(date.getFullYear()).slice(-2);
}

function isoDate(date) {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return date.getFullYear() + "-" + month + "-" + day;
}

function lastDayOfMonth(date) {
  return new Date(date.getFullYear(), date.getMonth() + 1, 0);
}

function updateDobLabels() {
  const from = document.getElementById("dob-from");
  const to = document.getElementById("dob-to");
  const fromIdx = Number(from.value);
  const toIdx = Number(to.value);
  document.getElementById("dob-from-label").textContent = monthList[fromIdx] ? formatMonthLabel(monthList[fromIdx]) : "—";
  document.getElementById("dob-to-label").textContent = monthList[toIdx] ? formatMonthLabel(monthList[toIdx]) : "—";
}

function syncDobSliders(reset) {
  const dates = rows.map((row) => row.dob).filter(Boolean).sort();
  const from = document.getElementById("dob-from");
  const to = document.getElementById("dob-to");
  const previousFrom = monthList[Number(from.value)];
  const previousTo = monthList[Number(to.value)];
  const wasFull = monthList.length && Number(from.value) === 0 && Number(to.value) === monthList.length - 1;
  if (!dates.length) {
    monthList = [];
    from.min = 0;
    from.max = 0;
    to.min = 0;
    to.max = 0;
    from.value = 0;
    to.value = 0;
    updateDobLabels();
    return;
  }
  monthList = buildMonthList(dates[0], dates[dates.length - 1]);
  const maxIdx = Math.max(0, monthList.length - 1);
  from.min = 0;
  from.max = maxIdx;
  to.min = 0;
  to.max = maxIdx;
  if (reset || wasFull || !previousFrom || !previousTo) {
    from.value = 0;
    to.value = maxIdx;
  } else {
    const fromIdx = monthList.findIndex((date) => date.getTime() === monthStart(previousFrom).getTime());
    const toIdx = monthList.findIndex((date) => date.getTime() === monthStart(previousTo).getTime());
    from.value = fromIdx >= 0 ? fromIdx : 0;
    to.value = toIdx >= 0 ? toIdx : maxIdx;
    if (Number(from.value) > Number(to.value)) to.value = from.value;
  }
  updateDobLabels();
}

function passesHerd(row) {
  if (herdFilter === "all") return true;
  return row.herd_status === herdFilter;
}

function passesDob(row) {
  if (!monthList.length) return true;
  const fromIdx = Number(document.getElementById("dob-from").value);
  const toIdx = Number(document.getElementById("dob-to").value);
  if (fromIdx <= 0 && toIdx >= monthList.length - 1) return true;
  if (!row.dob) return false;
  const fromIso = isoDate(monthList[fromIdx]);
  const toIso = isoDate(lastDayOfMonth(monthList[toIdx]));
  return row.dob >= fromIso && row.dob <= toIso;
}

function filteredRows() {
  const q = searchQuery();
  const bounds = readTraitBounds();
  return rows.filter((row) => {
    if (showFlushOnly && !flushHeifers.has(row.hbn)) return false;
    if (!passesHerd(row) || !passesDob(row) || !passesTraitFilters(row, bounds)) return false;
    if (!q) return true;
    return SEARCH_KEYS.some((key) => String(row[key] || "").toLowerCase().includes(q));
  });
}

function showingPicks() {
  return canFlushHeifers && Boolean(pickMode);
}

function resetPicked() {
  picked = new Set();
}

function setPicked(hbn, on) {
  if (!hbn) return;
  if (on) picked.add(hbn);
  else picked.delete(hbn);
}

function updateFlushControls() {
  if (!canFlushHeifers) return;
  const toggle = document.getElementById("flush-heifers-btn");
  const count = flushHeifers.size;
  toggle.textContent = count ? "Flush Heifers (" + count + ")" : "Flush Heifers";
  toggle.classList.toggle("selected", showFlushOnly);
  toggle.setAttribute("aria-pressed", showFlushOnly ? "true" : "false");
  document.getElementById("setup-flush-btn").hidden = !showFlushOnly;
  document.getElementById("remove-flush-heifers-btn").hidden = !showFlushOnly;
  document.getElementById("add-flush-heifers-btn").hidden = showFlushOnly;
}

function sortValue(row, key) {
  const column = activeColumns().find((col) => col.key === key) || catalogByKey(key);
  const value = row[key];
  const numeric = (column && (column.type === "num" || column.numeric)) || key === customIndexKey();
  if (column && column.type === "tick") return value ? 1 : 0;
  if (value === null || value === undefined || value === "") return numeric ? -Infinity : "";
  if (numeric) {
    const num = Number(value);
    return Number.isFinite(num) ? num : -Infinity;
  }
  return String(value).toLowerCase();
}

function sortedRows(source) {
  const copy = source.slice();
  copy.sort((a, b) => {
    const av = sortValue(a, sortState.key);
    const bv = sortValue(b, sortState.key);
    if (av < bv) return -1 * sortState.dir;
    if (av > bv) return 1 * sortState.dir;
    return String(a.visual_id || a.eartag || "").localeCompare(String(b.visual_id || b.eartag || ""));
  });
  return copy;
}

function fmtNum(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "—";
  return num.toLocaleString("en-GB", { maximumFractionDigits: 2 });
}

function proofMark(value) {
  if (String(value || "").trim().toUpperCase() === "G") {
    return '<span class="list-pill genomic">G</span>';
  }
  return "PA";
}

function cellHtml(row, col) {
  if ((col.key === "visual_id" || col.key === "eartag") && row.hbn && row[col.key]) {
    const from = PAGE.mode === "embryo" ? "embryo-calves" : "females";
    const href = String(PAGE.proofUrl || "").replace("__ID__", encodeURIComponent(row.hbn)) + "?from=" + from;
    return '<a class="proof-link" href="' + escapeHtml(href) + '">' + escapeHtml(String(row[col.key])) + "</a>";
  }
  if (col.type === "mark") return proofMark(row.data_type);
  if (col.type === "tick") {
    return row[col.key]
      ? '<span class="on-flush-tick" title="Upcoming flush" aria-label="Upcoming flush">✓</span>'
      : "";
  }
  if (col.type === "date") {
    if (col.key === "due_date") return escapeHtml(row.due_label || "—");
    return escapeHtml(row.dob_label || "—");
  }
  if (col.type === "num") return fmtNum(row[col.key]);
  const text = row[col.key];
  return escapeHtml(text == null || text === "" ? "—" : text);
}

function scheduleRender(resetPage) {
  if (resetPage) currentPage = 1;
  window.clearTimeout(renderTimer);
  renderTimer = window.setTimeout(renderTable, 80);
}

function renderTraitFilters() {
  const host = document.getElementById("trait-filters");
  const kept = readTraitBounds();
  const numeric = displayedKeys.map(catalogByKey).filter((col) => col && col.numeric);
  host.innerHTML = numeric.map((trait) => {
    const bound = kept.find((item) => item.key === trait.key) || {};
    const min = bound.min == null ? "" : bound.min;
    const max = bound.max == null ? "" : bound.max;
    return '<div class="trait-filter-row">' +
      "<label>" + escapeHtml(trait.label) + "</label>" +
      '<input type="number" data-key="' + escapeHtml(trait.key) + '" data-bound="min" step="any" placeholder="—" value="' + min + '">' +
      '<input type="number" data-key="' + escapeHtml(trait.key) + '" data-bound="max" step="any" placeholder="—" value="' + max + '">' +
      "</div>";
  }).join("");
}

function columnClass(col, index, columns) {
  const sireAt = columns.findIndex((item) => item.key === "sire_name");
  const classes = [];
  if (col.type === "num") classes.push("num");
  if (col.type === "mark") classes.push("mark");
  if (col.type === "tick") classes.push("tick");
  if (sireAt >= 0 && index > sireAt) classes.push("trait");
  if (sortState.key === col.key) classes.push(sortState.dir > 0 ? "sorted-asc" : "sorted-desc");
  return classes.filter(Boolean).join(" ");
}

function renderHead() {
  const columns = activeColumns();
  const pick = showingPicks()
    ? '<th class="pick"><input type="checkbox" id="pick-all" aria-label="Select the heifers on this page"></th>'
    : "";
  document.getElementById("females-head").innerHTML = pick + columns.map((col, index) => {
    const cls = columnClass(col, index, columns);
    return '<th data-sort="' + col.key + '"' + (cls ? ' class="' + cls + '"' : "") + ">" + escapeHtml(col.label) + "</th>";
  }).join("");
}

function syncPickAll() {
  const all = document.getElementById("pick-all");
  if (!all) return;
  const boxes = [...document.querySelectorAll("#table-body input[data-hbn]")];
  const checked = boxes.filter((box) => box.checked).length;
  all.checked = boxes.length > 0 && checked === boxes.length;
  all.indeterminate = checked > 0 && checked < boxes.length;
  all.disabled = boxes.length === 0;
}

function renderTable() {
  renderHead();
  const columns = activeColumns();
  const visible = sortedRows(filteredRows());
  const pageCount = Math.max(1, Math.ceil(visible.length / PAGE_SIZE));
  if (currentPage > pageCount) currentPage = pageCount;
  const start = (currentPage - 1) * PAGE_SIZE;
  const pageRows = visible.slice(start, start + PAGE_SIZE);
  const noun = PAGE.noun;
  const parts = [visible.length.toLocaleString("en-GB") + " " + (visible.length === 1 ? noun.one : noun.many)];
  if (visible.length !== rows.length) parts.push("of " + rows.length.toLocaleString("en-GB"));
  if (visible.length) parts.push("showing " + (start + 1) + "–" + (start + pageRows.length));
  document.getElementById("meta-line").textContent = parts.join(" · ");
  document.getElementById("page-label").textContent = "Page " + currentPage + " of " + pageCount;
  document.getElementById("page-prev").disabled = currentPage <= 1;
  document.getElementById("page-next").disabled = currentPage >= pageCount;
  const body = document.getElementById("table-body");
  if (!visible.length) {
    const empty = showFlushOnly && !flushHeifers.size
      ? "No flush heifers yet. Tick heifers and choose Add to Flush Heifers."
      : "No " + noun.many + " match the current filters.";
    body.innerHTML = '<tr><td colspan="' + (columns.length + (showingPicks() ? 1 : 0)) + '" class="empty-state">' +
      escapeHtml(empty) + "</td></tr>";
    syncPickAll();
    return;
  }
  body.innerHTML = pageRows.map((row) => {
    const selected = picked.has(row.hbn);
    const pick = showingPicks()
      ? '<td class="pick"><input type="checkbox" data-hbn="' + escapeHtml(row.hbn) + '"' +
        (selected ? " checked" : "") + ' aria-label="Select ' + escapeHtml(row.visual_id || row.eartag || row.hbn) + '"></td>'
      : "";
    return "<tr>" + pick + columns.map((col, index) => {
      const classes = columnClass(col, index, columns).split(" ").filter((name) => name && name !== "sorted-asc" && name !== "sorted-desc");
      const tone = col.type === "num" ? colourClass(col.key, row[col.key]) : "";
      if (tone) classes.push(tone);
      const cls = classes.join(" ");
      return "<td" + (cls ? ' class="' + cls + '"' : "") + ">" + cellHtml(row, col) + "</td>";
    }).join("") + "</tr>";
  }).join("");
  syncPickAll();
}

function applyPayload(data) {
  rows = data.rows || [];
  catalog = data.columns || [];
  adoptColumns(data);
  if (!sortTouched) {
    sortState.key = customIndexKey();
    sortState.dir = -1;
  }
  syncDobSliders(false);
  applyColourRules(data);
  if (canFlushHeifers) {
    flushHeifers = new Set(data.flush_heifers || []);
    resetPicked();
    addArmed = false;
    setupArmed = false;
    removeArmed = false;
    pickMode = "";
    updateFlushControls();
  }
  renderTraitFilters();
  renderTable();
}

function listItems(keys, selected, search, draggable) {
  const needle = search.trim().toLowerCase();
  return keys.filter((key) => {
    const col = catalogByKey(key);
    return col && (!needle || col.label.toLowerCase().includes(needle));
  }).map((key) => {
    const col = catalogByKey(key);
    const classes = selected.has(key) ? "selected" : "";
    return '<li data-key="' + escapeHtml(key) + '" class="' + classes + '"' +
      (draggable ? ' draggable="true"' : "") + ">" + escapeHtml(col.label) + "</li>";
  }).join("");
}

function renderColumnLists() {
  const available = catalog
    .filter((col) => !isDataTypeColumn(col) && !draftKeys.includes(col.key))
    .map((col) => col.key);
  document.getElementById("available-list").innerHTML = listItems(
    available,
    selectedAvailable,
    document.getElementById("available-search").value,
    false
  );
  document.getElementById("displayed-list").innerHTML = listItems(
    draftKeys,
    selectedDisplayed,
    document.getElementById("displayed-search").value,
    true
  );
}

function openColumns() {
  draftKeys = displayedKeys.slice();
  selectedAvailable = new Set();
  selectedDisplayed = new Set();
  document.getElementById("columns-note").textContent = PAGE.mode === "embryo"
    ? "Data type, calf, farm, eartag, dates, recipient, dam, and both sires stay on the table. Drag the displayed traits to change their order."
    : "Data type, visual ID, On Flush, eartag, date of birth, and sire stay on the table. Drag the displayed traits to change their order.";
  document.getElementById("columns-overlay").hidden = false;
  renderColumnLists();
}

function closeColumns() {
  document.getElementById("columns-overlay").hidden = true;
}

async function loadRows() {
  document.getElementById("meta-line").textContent = "Loading…";
  try {
    const res = await fetch(PAGE.apiUrl);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Failed to load females");
    applyPayload(data);
    if (data.imported) {
      showMessage(
        "Loaded " + data.imported.rows_imported.toLocaleString("en-GB") + " females from " + data.imported.filename + ".",
        "ok"
      );
    }
  } catch (err) {
    showMessage(err.message || "Failed to load females", "err");
    document.getElementById("meta-line").textContent = "";
  }
}

document.getElementById("females-head").addEventListener("click", (event) => {
  const th = event.target.closest("th[data-sort]");
  if (!th) return;
  const key = th.dataset.sort;
  sortTouched = true;
  if (sortState.key === key) sortState.dir *= -1;
  else {
    sortState.key = key;
    const column = activeColumns().find((col) => col.key === key);
    sortState.dir = column && column.type === "text" ? 1 : -1;
  }
  renderTable();
});
document.getElementById("search-input").addEventListener("input", () => scheduleRender(true));
function onDobSlider(changed) {
  const from = document.getElementById("dob-from");
  const to = document.getElementById("dob-to");
  if (changed === "from" && Number(from.value) > Number(to.value)) to.value = from.value;
  if (changed === "to" && Number(to.value) < Number(from.value)) from.value = to.value;
  updateDobLabels();
  scheduleRender(true);
}
document.getElementById("dob-from").addEventListener("input", () => onDobSlider("from"));
document.getElementById("dob-to").addEventListener("input", () => onDobSlider("to"));
document.getElementById("trait-filters").addEventListener("input", () => scheduleRender(true));
document.querySelectorAll(".herd-slicer .slicer-btn").forEach((button) => {
  button.addEventListener("click", () => {
    herdFilter = button.dataset.value || "all";
    document.querySelectorAll(".herd-slicer .slicer-btn").forEach((item) => {
      const selected = item === button;
      item.classList.toggle("selected", selected);
      item.setAttribute("aria-pressed", selected ? "true" : "false");
    });
    scheduleRender(true);
  });
});
document.getElementById("clear-filters-btn").addEventListener("click", () => {
  document.querySelectorAll("#trait-filters input").forEach((input) => { input.value = ""; });
  document.getElementById("search-input").value = "";
  herdFilter = "all";
  document.querySelectorAll(".herd-slicer .slicer-btn").forEach((item) => {
    const selected = item.dataset.value === "all";
    item.classList.toggle("selected", selected);
    item.setAttribute("aria-pressed", selected ? "true" : "false");
  });
  syncDobSliders(true);
  scheduleRender(true);
});
document.getElementById("page-prev").addEventListener("click", () => {
  if (currentPage > 1) {
    currentPage -= 1;
    renderTable();
  }
});
document.getElementById("page-next").addEventListener("click", () => {
  currentPage += 1;
  renderTable();
});
function renderColourRows() {
  const traits = numericColumns();
  const body = document.getElementById("colours-rows");
  if (!traits.length) {
    body.innerHTML = '<tr><td colspan="4" class="empty-state">Add a trait in Columns to set colours.</td></tr>';
    return;
  }
  body.innerHTML = traits.map((trait) => {
    const rule = colourRules[trait.key] || {};
    const direction = rule.direction === "low" ? "low" : "high";
    const green = rule.green == null ? "" : rule.green;
    const red = rule.red == null ? "" : rule.red;
    return '<tr data-key="' + escapeHtml(trait.key) + '">' +
      "<td>" + escapeHtml(trait.label) + "</td>" +
      '<td><select data-bound="direction">' +
      '<option value="high"' + (direction === "high" ? " selected" : "") + ">Higher</option>" +
      '<option value="low"' + (direction === "low" ? " selected" : "") + ">Lower</option>" +
      "</select></td>" +
      '<td><input type="number" data-bound="green" step="any" value="' + escapeHtml(green) + '"></td>' +
      '<td><input type="number" data-bound="red" step="any" value="' + escapeHtml(red) + '"></td>' +
      "</tr>";
  }).join("");
}

function openColours() {
  document.getElementById("colours-note").textContent = COLOURS_NOTE;
  document.getElementById("colours-overlay").hidden = false;
  renderColourRows();
}

function closeColours() {
  document.getElementById("colours-overlay").hidden = true;
}

document.getElementById("columns-btn").addEventListener("click", openColumns);
document.getElementById("colours-btn").addEventListener("click", openColours);
document.getElementById("colours-close").addEventListener("click", closeColours);
document.getElementById("colours-clear").addEventListener("click", () => {
  document.querySelectorAll("#colours-rows tr[data-key]").forEach((row) => {
    row.querySelector("select").value = "high";
    row.querySelectorAll("input").forEach((input) => { input.value = ""; });
  });
});
document.getElementById("colours-update").addEventListener("click", async () => {
  const next = Object.assign({}, colourRules);
  document.querySelectorAll("#colours-rows tr[data-key]").forEach((row) => {
    const key = row.dataset.key;
    const direction = row.querySelector("select").value === "low" ? "low" : "high";
    const green = row.querySelector('[data-bound="green"]').value.trim();
    const red = row.querySelector('[data-bound="red"]').value.trim();
    if (direction === "high" && green === "" && red === "") delete next[key];
    else next[key] = { direction: direction, green: green, red: red };
  });
  const btn = document.getElementById("colours-update");
  const note = document.getElementById("colours-note");
  btn.disabled = true;
  try {
    const res = await fetch(PAGE.coloursUrl, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(next),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Could not save colours");
    if (!Object.prototype.hasOwnProperty.call(data, "colour_rules")) {
      throw new Error("Could not save colours");
    }
    applyColourRules(data);
    closeColours();
    renderTable();
    showMessage("Colours updated.", "ok");
  } catch (err) {
    note.textContent = err.message || "Could not save colours";
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("columns-close").addEventListener("click", closeColumns);
document.getElementById("columns-default").addEventListener("click", () => {
  draftKeys = [];
  selectedDisplayed = new Set();
  renderColumnLists();
});
document.getElementById("columns-update").addEventListener("click", async () => {
  const btn = document.getElementById("columns-update");
  const note = document.getElementById("columns-note");
  btn.disabled = true;
  try {
    const res = await fetch(PAGE.columnsUrl, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(draftKeys),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Could not save columns");
    if (!Object.prototype.hasOwnProperty.call(data, "column_keys")) {
      throw new Error("Could not save columns");
    }
    useColumnKeys(data);
    closeColumns();
    renderTraitFilters();
    renderTable();
    showMessage("Columns updated.", "ok");
  } catch (err) {
    note.textContent = err.message || "Could not save columns";
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("columns-add").addEventListener("click", () => {
  selectedAvailable.forEach((key) => {
    if (!draftKeys.includes(key)) draftKeys.push(key);
  });
  selectedAvailable = new Set();
  renderColumnLists();
});
document.getElementById("columns-remove").addEventListener("click", () => {
  draftKeys = draftKeys.filter((key) => !selectedDisplayed.has(key));
  selectedDisplayed = new Set();
  renderColumnLists();
});
document.getElementById("available-search").addEventListener("input", renderColumnLists);
document.getElementById("displayed-search").addEventListener("input", renderColumnLists);
document.getElementById("available-list").addEventListener("click", (event) => {
  const item = event.target.closest("li[data-key]");
  if (!item) return;
  if (selectedAvailable.has(item.dataset.key)) selectedAvailable.delete(item.dataset.key);
  else selectedAvailable.add(item.dataset.key);
  renderColumnLists();
});
document.getElementById("displayed-list").addEventListener("click", (event) => {
  const item = event.target.closest("li[data-key]");
  if (!item) return;
  if (selectedDisplayed.has(item.dataset.key)) selectedDisplayed.delete(item.dataset.key);
  else selectedDisplayed.add(item.dataset.key);
  renderColumnLists();
});
document.getElementById("displayed-list").addEventListener("dragstart", (event) => {
  const item = event.target.closest("li[data-key]");
  if (!item) return;
  dragKey = item.dataset.key;
});
document.getElementById("displayed-list").addEventListener("dragover", (event) => {
  if (event.target.closest("li[data-key]")) event.preventDefault();
});
document.getElementById("displayed-list").addEventListener("drop", (event) => {
  const item = event.target.closest("li[data-key]");
  if (!item || !dragKey || item.dataset.key === dragKey) return;
  event.preventDefault();
  const from = draftKeys.indexOf(dragKey);
  const to = draftKeys.indexOf(item.dataset.key);
  if (from < 0 || to < 0) return;
  draftKeys.splice(from, 1);
  draftKeys.splice(to, 0, dragKey);
  dragKey = "";
  renderColumnLists();
});

const uploadButton = document.getElementById("upload-btn");
let uploadBusy = false;
if (uploadButton) {
  const uploadInput = document.getElementById("upload-input");
  function setUploadBusy(busy) {
    uploadBusy = busy;
    uploadButton.disabled = busy;
    uploadButton.textContent = busy ? "Uploading…" : "Upload results";
    uploadButton.setAttribute("aria-busy", busy ? "true" : "false");
  }
  uploadButton.addEventListener("click", () => {
    if (uploadBusy) return;
    uploadInput.click();
  });
  uploadInput.addEventListener("change", async () => {
    if (uploadBusy) return;
    const file = uploadInput.files && uploadInput.files[0];
    if (!file) return;
    setUploadBusy(true);
    uploadInput.value = "";
    showMessage("Uploading the results file. This can take a minute.", "busy");
    document.getElementById("meta-line").textContent = "Uploading…";
    const body = new FormData();
    body.append("file", file);
    try {
      const res = await fetch(PAGE.uploadUrl, { method: "POST", body });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || "Upload failed");
      applyPayload(data);
      showMessage(
        "Loaded " + data.imported.rows_imported.toLocaleString("en-GB") + " females from " + data.imported.filename + ".",
        "ok"
      );
    } catch (err) {
      showMessage(err.message || "Upload failed", "err");
      renderTable();
    } finally {
      setUploadBusy(false);
    }
  });
}

const presetSearch = new URLSearchParams(window.location.search).get("q");
if (presetSearch) document.getElementById("search-input").value = presetSearch;

if (canFlushHeifers) {
  document.getElementById("flush-heifers-btn").addEventListener("click", () => {
    showFlushOnly = !showFlushOnly;
    pickMode = "";
    addArmed = false;
    setupArmed = false;
    removeArmed = false;
    resetPicked();
    updateFlushControls();
    scheduleRender(true);
  });
  document.getElementById("add-flush-heifers-btn").addEventListener("click", () => {
    if (!addArmed) {
      addArmed = true;
      pickMode = "add";
      resetPicked();
      showMessage("Tick the heifers to add, then choose Add to Flush Heifers again.");
      renderTable();
      return;
    }
    saveFlushHeifers("add");
  });
  document.getElementById("remove-flush-heifers-btn").addEventListener("click", () => {
    if (!removeArmed) {
      removeArmed = true;
      setupArmed = false;
      pickMode = "remove";
      resetPicked();
      showMessage("Tick the heifers to remove, then choose Remove again.");
      renderTable();
      return;
    }
    saveFlushHeifers("remove");
  });
  document.getElementById("setup-flush-btn").addEventListener("click", () => {
    if (!setupArmed) {
      setupArmed = true;
      removeArmed = false;
      pickMode = "setup";
      resetPicked();
      showMessage("Tick the heifers to flush, then choose Set Up Flush again.");
      renderTable();
      return;
    }
    const hbns = [...picked];
    if (!hbns.length) {
      showMessage("Tick the heifers to flush.", "err");
      return;
    }
    const overlay = document.getElementById("flush-date-overlay");
    const input = document.getElementById("flush-date-input");
    input.value = isoDate(new Date());
    document.getElementById("flush-date-note").textContent =
      hbns.length === 1
        ? "One flush card is made for the ticked heifer."
        : hbns.length + " flush cards are made, one for each ticked heifer.";
    overlay.hidden = false;
  });
  document.getElementById("flush-date-cancel").addEventListener("click", () => {
    document.getElementById("flush-date-overlay").hidden = true;
  });
  document.getElementById("flush-date-save").addEventListener("click", () => createFlushCards());
  document.getElementById("females-table").addEventListener("change", (event) => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || box.type !== "checkbox") return;
    if (box.id === "pick-all") {
      document.querySelectorAll("#table-body input[data-hbn]").forEach((item) => {
        item.checked = box.checked;
        setPicked(item.dataset.hbn, box.checked);
      });
      box.indeterminate = false;
      return;
    }
    if (box.dataset.hbn) {
      setPicked(box.dataset.hbn, box.checked);
      syncPickAll();
    }
  });
}

async function saveFlushHeifers(mode) {
  const hbns = [...picked];
  if (!hbns.length) {
    showMessage(mode === "add" ? "Tick the heifers to add." : "Tick the heifers to remove.", "err");
    return;
  }
  const addBtn = document.getElementById("add-flush-heifers-btn");
  const removeBtn = document.getElementById("remove-flush-heifers-btn");
  addBtn.disabled = true;
  removeBtn.disabled = true;
  showMessage(mode === "add" ? "Adding to Flush Heifers…" : "Removing from Flush Heifers…");
  try {
    const res = await fetch(PAGE.flushHeifersUrl, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(mode === "add" ? { add: hbns } : { remove: hbns }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Could not save Flush Heifers");
    applyPayload(data);
    if (mode === "add") {
      showFlushOnly = true;
      updateFlushControls();
      renderTable();
    }
    const count = (data.flush_heifers || []).length;
    showMessage(
      mode === "add"
        ? "Added to Flush Heifers. " + count + " saved."
        : "Removed from Flush Heifers. " + count + " saved.",
      "ok"
    );
  } catch (err) {
    showMessage(err.message, "err");
  } finally {
    addBtn.disabled = false;
    removeBtn.disabled = false;
  }
}

async function createFlushCards() {
  const hbns = [...picked];
  const flushDate = document.getElementById("flush-date-input").value;
  const saveBtn = document.getElementById("flush-date-save");
  if (!flushDate) {
    document.getElementById("flush-date-note").textContent = "Enter the flush date.";
    return;
  }
  saveBtn.disabled = true;
  try {
    const res = await fetch(PAGE.setupFlushUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hbns: hbns, flush_date: flushDate }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Could not create flush cards");
    document.getElementById("flush-date-overlay").hidden = true;
    applyPayload(data);
    showFlushOnly = true;
    updateFlushControls();
    renderTable();
    const created = data.created || hbns.length;
    const href = data.flushes_url || PAGE.flushesUrl || "/genetics/flushes";
    const el = document.getElementById("status-message");
    el.className = "message ok";
    el.innerHTML = (created === 1 ? "1 flush card created. " : created + " flush cards created. ") +
      '<a href="' + escapeHtml(href) + '">Open Upcoming flushes</a> to add sires.';
  } catch (err) {
    document.getElementById("flush-date-note").textContent = err.message || "Could not create flush cards";
  } finally {
    saveBtn.disabled = false;
  }
}

loadRows();
