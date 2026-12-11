(() => {
  const root = document.getElementById("room-display");
  if (!root) return;

  const BOARD_MS = Number(root.dataset.boardMs) || 20000;
  const REFRESH_MS = Number(root.dataset.refreshMs) || 60000;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const STATUSES = new Set(["green", "yellow", "red", "purple", "unknown"]);

  const API = root.dataset.api || "";

  const titleEl = document.getElementById("room-title");
  const noteEl = document.getElementById("room-note");
  const boardEl = document.getElementById("room-board");
  const clockEl = document.getElementById("room-clock");
  const progressEl = document.getElementById("room-progress-bar");

  let payload = null;
  let boards = [];
  let index = 0;
  let timer = 0;
  let started = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function statusClass(status) {
    return "status-" + (STATUSES.has(status) ? status : "unknown");
  }

  function pairFigure(node, primary, secondary, unit) {
    const main = primary || "—";
    const other = secondary || "—";
    if (secondary == null || secondary === "" || (main === "—" && other === "—")) {
      node.textContent = main;
      return;
    }
    const pair = el("span", "room-metric-pair");
    pair.append(el("span", "room-metric-count", main));
    if (unit) {
      const rate = el("span", "room-metric-rate");
      rate.setAttribute(
        "aria-label",
        other === "—" ? "Cases per 100 cows unavailable" : other + " cases per 100 cows",
      );
      rate.append(el("span", "room-metric-pct", other), el("span", "room-metric-unit", unit));
      pair.append(rate);
    } else {
      pair.append(el("span", "room-metric-pct", other));
    }
    node.append(pair);
  }

  function metricCard(metric) {
    const card = el("div", "room-metric " + statusClass(metric && metric.status));
    const value = el("p", "room-metric-value");
    const compare = el("p", "room-metric-compare");
    pairFigure(value, metric && metric.value, metric && metric.percent, metric && metric.percent_unit);
    pairFigure(compare, metric && metric.compare, metric && metric.compare_percent);
    card.append(el("p", "room-metric-label", (metric && metric.label) || ""), value, compare);
    return card;
  }

  function showMessage(text) {
    boardEl.replaceChildren(el("p", "room-clear", text));
  }

  function columnCount(count) {
    if (count >= 9) return 3;
    if (count >= 5) return 4;
    return Math.max(count, 1);
  }

  function metricRow(metrics) {
    const row = el("div", "room-metric-row");
    row.style.setProperty("--cols", String(columnCount(metrics.length)));
    metrics.forEach((metric) => row.append(metricCard(metric)));
    return row;
  }

  function lineSvg(values) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 100 40");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    const finite = values.filter((value) => value != null);
    const min = Math.min(0, ...finite);
    const max = Math.max(...finite);
    const span = max - min || 1;
    const coords = [];
    values.forEach((value, index) => {
      if (value == null) return;
      const x = values.length === 1 ? 50 : (index / (values.length - 1)) * 100;
      const y = 38 - ((value - min) / span) * 34;
      coords.push(x.toFixed(2) + "," + y.toFixed(2));
    });
    const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.setAttribute("points", coords.join(" "));
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "currentColor");
    line.setAttribute("stroke-width", "1.8");
    line.setAttribute("vector-effect", "non-scaling-stroke");
    line.setAttribute("stroke-linejoin", "round");
    line.setAttribute("stroke-linecap", "round");
    svg.append(line);
    return svg;
  }

  function barSvg(values) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 100 40");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "room-bars");
    const finite = values.filter((value) => value != null);
    const max = Math.max(0, ...finite);
    const span = max || 1;
    const count = Math.max(values.length, 1);
    const slot = 100 / count;
    const barWidth = Math.max(slot * 0.62, 0.8);
    const baseline = document.createElementNS("http://www.w3.org/2000/svg", "line");
    baseline.setAttribute("x1", "0");
    baseline.setAttribute("x2", "100");
    baseline.setAttribute("y1", "38");
    baseline.setAttribute("y2", "38");
    baseline.setAttribute("stroke", "currentColor");
    baseline.setAttribute("stroke-width", "1");
    baseline.setAttribute("vector-effect", "non-scaling-stroke");
    baseline.setAttribute("opacity", "0.35");
    svg.append(baseline);
    values.forEach((value, index) => {
      if (value == null || value <= 0) return;
      const height = Math.max((value / span) * 34, 0.8);
      const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", (index * slot + (slot - barWidth) / 2).toFixed(2));
      rect.setAttribute("y", (38 - height).toFixed(2));
      rect.setAttribute("width", barWidth.toFixed(2));
      rect.setAttribute("height", height.toFixed(2));
      rect.setAttribute("fill", "currentColor");
      svg.append(rect);
    });
    return svg;
  }

  function chartCard(chart, bars) {
    const card = el("section", "room-chart" + (bars ? " is-bars" : ""));
    card.append(el("h2", "room-chart-label", (chart && chart.label) || ""));
    const points = (chart && chart.points) || [];
    const numbers = points.map((point) => {
      const value = point && point.value;
      return typeof value === "number" && Number.isFinite(value) ? value : null;
    });
    const present = numbers.filter((value) => value != null);
    if (!present.length) {
      card.append(el("p", "room-chart-empty", "No figures"));
      return card;
    }
    const latest = present[present.length - 1];
    const shown = Number.isInteger(latest)
      ? latest.toLocaleString("en-GB")
      : latest.toLocaleString("en-GB", { maximumFractionDigits: 1 });
    const suffix = chart && chart.suffix === "%" ? "%" : "";
    card.append(el("p", "room-chart-now", shown + suffix));
    card.append(bars ? barSvg(numbers) : lineSvg(numbers));
    const labelled = points.filter((point) => point && point.label);
    const first = labelled[0];
    const last = labelled[labelled.length - 1];
    card.append(el("p", "room-chart-range", first && last ? first.label + " – " + last.label : ""));
    return card;
  }

  function renderCharts(data) {
    const page = el("div", "room-charts");
    const bars = data && data.chart === "bar";
    (data.charts || []).slice(0, 4).forEach((chart) => page.append(chartCard(chart, bars)));
    boardEl.replaceChildren(page);
  }

  function paintFarmColor(color) {
    if (!progressEl) return;
    progressEl.style.background = /^#[0-9a-fA-F]{6}$/.test(color || "") ? color : "";
  }

  function renderMetrics(metrics) {
    const page = el("div", "room-farm-page");
    page.append(metricRow(metrics || []));
    boardEl.replaceChildren(page);
  }

  function renderYoungstock(data) {
    const groups = data.groups || [];
    const page = el("div", "room-young");
    page.style.setProperty("--cols", String(Math.max(groups.length, 1)));
    groups.forEach((group) => {
      const band = el("section", "room-band");
      band.append(el("h2", "room-band-label", group.label || ""));
      if (group.detail) band.append(el("p", "room-farm-detail", group.detail));
      band.append(metricRow(group.metrics || []));
      page.append(band);
    });
    boardEl.replaceChildren(page);
  }

  function adCard(figure) {
    const card = el("div", "room-ad-card");
    card.append(
      el("p", "room-metric-label", (figure && figure.label) || ""),
      el("p", "room-metric-value", (figure && figure.value) || "—")
    );
    if (figure && figure.unit) card.append(el("p", "room-metric-unit", figure.unit));
    if (figure && figure.day) card.append(el("p", "room-metric-compare", figure.day));
    return card;
  }

  function renderAd(data) {
    const summary = el("div", "room-ad-summary room-fill");
    summary.append(adCard(data.gas_yield), adCard(data.plant_efficiency), adCard(data.feed_cost));
    boardEl.replaceChildren(summary);
  }

  function renderLimits(data) {
    const outside = el("section", "room-outside room-fill");
    const day = data && data.label;
    outside.append(el("h2", "room-alert-heading", day ? "Outside limits · " + day : "Outside limits"));
    const tiles = (data && data.tiles) || [];
    if (!tiles.length) {
      outside.append(el("p", "room-clear", "Nothing is outside its limits."));
    } else {
      const list = el("div", "room-alerts" + (tiles.length > 6 ? " is-crowded" : ""));
      tiles.forEach((tile) => {
        const tone = tile.tone === "below" ? "below" : "above";
        const card = el("article", "room-alert tone-" + tone);
        if (tile.code) card.append(el("p", "room-alert-kicker", tile.code));
        const figure = el("p", "room-alert-figure", tile.figure || "—");
        if (tile.unit) {
          const unit = el("span", "room-metric-unit", " " + tile.unit);
          figure.append(unit);
        }
        card.append(el("p", "room-alert-name", tile.label || ""), figure);
        if (tile.note) card.append(el("p", "room-alert-note", tile.note));
        list.append(card);
      });
      outside.append(list);
    }
    boardEl.replaceChildren(outside);
  }

  function render() {
    const name = boards[index];
    const page = name && payload ? payload[name] : null;
    if (!name || !payload) {
      titleEl.textContent = "Display";
      noteEl.textContent = "";
      paintFarmColor("");
      showMessage("No production, health, or AD figures for this sign-in.");
      return;
    }
    const farm = payload.farm || "";
    const pageTitle = (page && page.title) || name;
    titleEl.textContent = farm ? farm + " · " + pageTitle : pageTitle;
    noteEl.textContent = (page && page.note) || "";
    paintFarmColor(payload.color || "");
    if (!page || page.error) {
      showMessage("Figures are not available right now.");
      return;
    }
    if (name === "summary") renderAd(page);
    else if (name === "limits") renderLimits(page);
    else if (name === "youngstock") renderYoungstock(page);
    else if (page.charts) renderCharts(page);
    else renderMetrics(page.metrics || []);
  }

  function startProgress() {
    if (!progressEl) return;
    progressEl.style.animation = "none";
    if (reduceMotion || boards.length < 2) {
      progressEl.style.transform = "scaleX(1)";
      return;
    }
    void progressEl.offsetWidth;
    progressEl.style.animation = "room-fill " + BOARD_MS + "ms linear forwards";
  }

  function advance() {
    if (boards.length > 1) index = (index + 1) % boards.length;
    render();
    startProgress();
    timer = window.setTimeout(advance, BOARD_MS);
  }

  function apply(data) {
    const next = Array.isArray(data.boards) ? data.boards.filter((name) => data[name]) : [];
    const current = boards[index];
    payload = data;
    boards = next;
    const found = boards.indexOf(current);
    index = found >= 0 ? found : 0;
    render();
    if (!started) {
      started = true;
      startProgress();
      timer = window.setTimeout(advance, BOARD_MS);
    }
  }

  function paintClock() {
    if (!clockEl) return;
    clockEl.textContent = new Date().toLocaleTimeString("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: "Europe/London",
    });
  }

  async function refresh() {
    try {
      const res = await fetch(API, { cache: "no-store" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error("status");
      apply(data);
    } catch (_err) {
      if (!payload) showMessage("Figures are not available right now.");
    }
  }

  paintClock();
  window.setInterval(paintClock, 1000);
  refresh();
  window.setInterval(refresh, REFRESH_MS);

  let leaving = false;

  function leaveToMenu() {
    if (leaving) return;
    leaving = true;
    window.clearTimeout(timer);
    const menu = root.dataset.menu || "/?menu=display";
    const parts = location.pathname.split("/").filter(Boolean);
    const focus = parts[0] === "display" && parts[1] && parts[1] !== "api" ? parts[1] : "";
    const url = new URL(menu, location.origin);
    if (focus) url.searchParams.set("focus", focus);
    window.location.assign(url.pathname + url.search);
  }

  const BACK_KEYS = new Set(["Escape", "Backspace", "Back", "BrowserBack", "GoBack", "XF86Back"]);
  const BACK_CODES = new Set([4, 461, 10009]);

  window.addEventListener("keydown", (event) => {
    if (event.key.indexOf("Arrow") === 0 || event.key === "Enter") {
      event.preventDefault();
      return;
    }
    if (BACK_KEYS.has(event.key) || BACK_CODES.has(event.keyCode)) {
      event.preventDefault();
      leaveToMenu();
    }
  });
})();
