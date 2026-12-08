// The study page runs the extension's own viewer, marks, pen and background scripts
// (served from extension/ at /study/), outside an extension. This gives them the few
// chrome.* calls they make: messages go between the scripts of this page (background.js
// answers "marks:load", "marks:add" and "marks:delete" by calling the mini PC, the same
// origin, signed in by the cookie), and storage is this browser's localStorage.
//
// A classic script with no names of its own at the top: background.js, loaded next,
// declares its global consts in the same scope.
(() => {
  const PREFIX = "studyCompanion.";
  const listeners = new Set();
  const sessionStore = new Map();

  const read = (key) => {
    if (key === "config") return { server: location.origin, token: "" }; // never stored
    try {
      const raw = localStorage.getItem(PREFIX + key);
      return raw == null ? undefined : JSON.parse(raw);
    } catch {
      return undefined; // a private window, or blocked storage
    }
  };
  const write = (key, value) => {
    if (key === "config") return;
    try {
      localStorage.setItem(PREFIX + key, JSON.stringify(value));
    } catch {}
  };
  const forget = (key) => {
    try {
      localStorage.removeItem(PREFIX + key);
    } catch {}
  };
  const names = (keys) => (keys == null ? [] : typeof keys === "string" ? [keys] : Array.isArray(keys) ? keys : Object.keys(keys));

  // Every listener of the page gets the message on a later task; the first answer wins.
  function sendMessage(message) {
    return new Promise((resolve) => {
      setTimeout(() => {
        let answered = false;
        let waiting = false;
        const sendResponse = (value) => {
          if (answered) return;
          answered = true;
          resolve(value);
        };
        const sender = { id: "study-page", url: location.href };
        for (const listener of [...listeners]) {
          try {
            if (listener(message, sender, sendResponse) === true) waiting = true;
          } catch (error) {
            console.warn(error);
          }
        }
        if (!answered && !waiting) resolve(undefined);
      }, 0);
    });
  }

  const event = (set) => ({
    addListener: (fn) => set.add(fn),
    removeListener: (fn) => set.delete(fn),
    hasListener: (fn) => set.has(fn),
  });
  const nothing = { addListener() {}, removeListener() {}, hasListener: () => false };

  globalThis.chrome = {
    runtime: {
      id: "study-page",
      getURL: (path) => new URL(path, `${location.origin}/study/`).href,
      // WORKER_VERSION is background.js's own const, read when asked, so "worker:hello" matches.
      getManifest: () => ({ version: typeof WORKER_VERSION === "string" ? WORKER_VERSION : "0" }),
      sendMessage,
      onMessage: event(listeners),
    },
    storage: {
      local: {
        async get(keys) {
          const out = {};
          const wanted = keys == null ? ["config"] : names(keys);
          for (const key of wanted) {
            const value = read(key);
            if (value !== undefined) out[key] = value;
            else if (keys && typeof keys === "object" && !Array.isArray(keys)) out[key] = keys[key];
          }
          return out;
        },
        async set(items) {
          for (const [key, value] of Object.entries(items || {})) write(key, value);
        },
        async remove(keys) {
          for (const key of names(keys)) forget(key);
        },
      },
      session: {
        async get(keys) {
          const out = {};
          const wanted = keys == null ? [...sessionStore.keys()] : names(keys);
          for (const key of wanted) if (sessionStore.has(key)) out[key] = sessionStore.get(key);
          return out;
        },
        async set(items) {
          for (const [key, value] of Object.entries(items || {})) sessionStore.set(key, value);
        },
      },
    },
    tabs: {
      getCurrent: async () => null,
      sendMessage: async () => undefined,
      onUpdated: nothing,
    },
    sidePanel: { setPanelBehavior: async () => {} },
    commands: { onCommand: nothing },
  };
})();
