/* Back sits beside Refresh. It returns to the in-app page that opened
   this one (a Home screen such as Health, or any other page), and it
   stays hidden when this tab has no previous page. The sidebar is not
   used: parent items only open menus, they are not pages to return to. */
(function () {
  const STACK_KEY = "dairyDashboard.navStack";
  const BACK_FLAG = "dairyDashboard.navBack";
  const MAX_STACK = 40;

  function navigationType() {
    try {
      const nav = performance.getEntriesByType("navigation")[0];
      return (nav && nav.type) || "";
    } catch (_err) {
      return "";
    }
  }

  function safePath(value) {
    return typeof value === "string" && value.charAt(0) === "/" && value.charAt(1) !== "/";
  }

  function pageKey() {
    const url = new URL(window.location.href);
    url.searchParams.delete("pwa_reload");
    const query = url.searchParams.toString();
    return url.pathname + (query ? "?" + query : "");
  }

  function readStack() {
    try {
      const raw = sessionStorage.getItem(STACK_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      if (!Array.isArray(parsed)) return [];
      return parsed.filter(safePath);
    } catch (_err) {
      return [];
    }
  }

  function writeStack(stack) {
    const out = [];
    stack.forEach((item) => {
      if (!safePath(item)) return;
      if (out.length && out[out.length - 1] === item) return;
      out.push(item);
    });
    const capped = out.length > MAX_STACK ? out.slice(out.length - MAX_STACK) : out;
    try {
      sessionStorage.setItem(STACK_KEY, JSON.stringify(capped));
    } catch (_err) {}
    return capped;
  }

  function syncButton() {
    const button = document.getElementById("topbarBack");
    if (!button) return;
    button.hidden = readStack().length < 2;
  }

  function noteCurrentUrl() {
    const here = pageKey();
    const stack = readStack();
    if (!stack.length || stack[stack.length - 1] === here) {
      syncButton();
      return;
    }
    stack[stack.length - 1] = here;
    writeStack(stack);
    syncButton();
  }

  function remember() {
    const here = pageKey();
    let stack = readStack();
    let backTo = null;
    try {
      backTo = sessionStorage.getItem(BACK_FLAG);
      if (backTo) sessionStorage.removeItem(BACK_FLAG);
    } catch (_err) {}

    if (backTo) {
      if (backTo === here) {
        const idx = stack.lastIndexOf(here);
        stack = idx >= 0 ? stack.slice(0, idx + 1) : [here];
      } else {
        stack = [here];
      }
    } else if (navigationType() === "reload" || (stack.length && stack[stack.length - 1] === here)) {
      if (!stack.length) stack = [here];
      else stack[stack.length - 1] = here;
    } else if (navigationType() === "back_forward") {
      const idx = stack.lastIndexOf(here);
      stack = idx >= 0 ? stack.slice(0, idx + 1) : [here];
    } else {
      stack.push(here);
    }
    writeStack(stack);
  }

  remember();

  const replaceState = history.replaceState.bind(history);
  history.replaceState = function () {
    const result = replaceState.apply(history, arguments);
    noteCurrentUrl();
    return result;
  };

  document.addEventListener(
    "click",
    (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
      }
      const target = event.target;
      const link = target && target.closest ? target.closest("a[href]") : null;
      if (!link || link.hasAttribute("download")) return;
      if (link.target && link.target !== "_self") return;
      let url;
      try {
        url = new URL(link.href, window.location.href);
      } catch (_err) {
        return;
      }
      if (url.origin !== window.location.origin) return;
      noteCurrentUrl();
    },
    true
  );

  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    const here = pageKey();
    const stack = readStack();
    if (stack.length && stack[stack.length - 1] === here) {
      syncButton();
      return;
    }
    const idx = stack.lastIndexOf(here);
    writeStack(idx >= 0 ? stack.slice(0, idx + 1) : stack.concat(here));
    syncButton();
  });

  function bind() {
    syncButton();
    const button = document.getElementById("topbarBack");
    if (!button || button.dataset.bound === "1") return;
    button.dataset.bound = "1";
    button.addEventListener("click", () => {
      const stack = readStack();
      if (stack.length < 2) return;
      const prev = stack[stack.length - 2];
      if (!safePath(prev)) return;
      try {
        sessionStorage.setItem(BACK_FLAG, prev);
      } catch (_err) {}
      button.disabled = true;
      window.location.assign(prev);
    });
  }

  bind();
  if (!document.getElementById("topbarBack")) {
    document.addEventListener("DOMContentLoaded", bind);
  }
})();
