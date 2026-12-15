/* Collapse a burst of filter changes into one request, and cancel the
   request that burst replaces. Farm buttons, parity, semen, sliders and
   fiscal year all call the page's loader once per click; wrap that loader
   (or share a lane) so only the last combination is fetched.

   Each wrap() or lane() has its own timer and AbortController. Two charts
   on the same page do not cancel each other. */
(function (root) {
  const DEFAULT_DELAY_MS = 300;

  function isAbort(err) {
    return !!(err && (err.name === "AbortError" || err.code === 20));
  }

  function createLane() {
    let timer = null;
    let controller = null;
    let generation = 0;
    let pending = [];
    let queued = null;

    function settle(gen, value, error) {
      const ready = [];
      const rest = [];
      pending.forEach((item) => {
        if (item.gen === gen) ready.push(item);
        else rest.push(item);
      });
      pending = rest;
      ready.forEach((item) => {
        if (error) item.reject(error);
        else item.resolve(value);
      });
    }

    function start(gen) {
      const task = queued;
      queued = null;
      if (gen !== generation || typeof task !== "function") return;
      if (controller) controller.abort();
      const runController = new AbortController();
      controller = runController;
      const signal = runController.signal;
      Promise.resolve()
        .then(() => task(signal))
        .then(
          (value) => {
            if (gen !== generation || signal.aborted) return;
            settle(gen, value, null);
          },
          (err) => {
            if (gen !== generation || signal.aborted || isAbort(err)) return;
            settle(gen, null, err);
          }
        );
    }

    function delayMs() {
      const configured = root.FilterLoad && root.FilterLoad.delay;
      return typeof configured === "number" ? configured : DEFAULT_DELAY_MS;
    }

    function enqueue(task, delay) {
      const gen = ++generation;
      queued = task;
      pending.forEach((item) => {
        item.gen = gen;
      });
      if (controller) {
        controller.abort();
        controller = null;
      }
      clearTimeout(timer);
      const wait = delay == null ? delayMs() : delay;
      return new Promise((resolve, reject) => {
        pending.push({ gen, resolve, reject });
        timer = setTimeout(() => start(gen), wait);
      });
    }

    function wrap(task) {
      let opened = false;
      function wrapped(...args) {
        const run = (signal) => task(signal, ...args);
        if (!opened) {
          opened = true;
          return enqueue(run, 0);
        }
        return enqueue(run, null);
      }
      wrapped.now = (...args) => {
        opened = true;
        return enqueue((signal) => task(signal, ...args), 0);
      };
      wrapped.schedule = (...args) => {
        opened = true;
        return enqueue((signal) => task(signal, ...args), null);
      };
      return wrapped;
    }

    return {
      schedule(task) {
        return enqueue(task, null);
      },
      now(task) {
        return enqueue(task, 0);
      },
      wrap,
    };
  }

  const named = new Map();

  function lane(name) {
    if (name == null) return createLane();
    const key = String(name);
    if (!named.has(key)) named.set(key, createLane());
    return named.get(key);
  }

  const shared = createLane();

  root.FilterLoad = {
    delay: DEFAULT_DELAY_MS,
    isAbort,
    schedule(task) {
      return shared.schedule(task);
    },
    now(task) {
      return shared.now(task);
    },
    wrap(task) {
      return createLane().wrap(task);
    },
    lane,
    submit(form) {
      return shared.schedule(() => {
        if (form) form.submit();
      });
    },
  };
})(typeof window !== "undefined" ? window : globalThis);
