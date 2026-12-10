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
  }

  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      show(tab.getAttribute("data-ad-tab"));
    });
  });

  pinSheets();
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

  if (form) {
    form.addEventListener("input", function () {
      form.dataset.dirty = "1";
    });
    form.addEventListener("change", function () {
      form.dataset.dirty = "1";
    });
    form.addEventListener("submit", function () {
      form.dataset.dirty = "";
    });
  }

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
      var chosen = input.parentElement && input.parentElement.querySelector(".ad-photo-chosen");
      if (!chosen) return;
      var file = input.files && input.files[0];
      chosen.textContent = file ? file.name : "";
    });
  });
})();
