(function () {
  var page = document.querySelector(".ad-page");
  var form = document.getElementById("adDayForm");
  if (!page || !form) return;

  var viewInput = document.getElementById("adView");
  var tabs = Array.prototype.slice.call(document.querySelectorAll("[data-ad-tab]"));
  var panels = Array.prototype.slice.call(document.querySelectorAll("[data-ad-panel]"));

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
  }

  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      show(tab.getAttribute("data-ad-tab"));
    });
  });

  form.addEventListener("input", function () {
    form.dataset.dirty = "1";
  });
  form.addEventListener("change", function () {
    form.dataset.dirty = "1";
  });
  form.addEventListener("submit", function () {
    form.dataset.dirty = "";
  });

  function confirmLeave(event) {
    if (form.dataset.dirty === "1" && !window.confirm("This day has unsaved changes. Leave without saving?")) {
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
      if (form.dataset.dirty === "1" && !window.confirm("This day has unsaved changes. Leave without saving?")) {
        dateInput.value = dateInput.getAttribute("data-current") || dateInput.value;
        return;
      }
      var url = new URL(window.location.href);
      url.searchParams.set("date", dateInput.value);
      url.searchParams.set("view", (viewInput && viewInput.value) || "readings");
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
