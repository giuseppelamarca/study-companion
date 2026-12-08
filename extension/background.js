// Clicking the toolbar icon opens the side panel; panel.js does the studying.
//
// This worker also serves marks.js and ink.js, the scripts that mark passages and draw on
// pages. It looks up the study session for the tab's address and talks to the mini PC for
// it, so the page scripts never hold the address or the token. It looks the address up in
// a list of all studied addresses fetched now and then, so the mini PC is not told every
// page you open.
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(console.error);

const PAGES_TTL_MS = 60_000;
const MARKS_TTL_MS = 3_000; // the frames of one page ask together

let pagesRequest = null; // { at, promise } for the list of studied addresses
const marksRequests = new Map(); // session id -> { at, promise }

async function api(path, { method = "GET", body } = {}) {
  const { config } = await chrome.storage.local.get("config");
  if (!config || !config.server) throw new Error("Open the Study Companion panel and set the mini PC address first.");
  let response;
  try {
    response = await fetch(config.server.replace(/\/+$/, "") + path, {
      method,
      headers: {
        "X-Companion": "1",
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(config.token ? { Authorization: `Bearer ${config.token}` } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Cannot reach the mini PC.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(readable(data, response.status)), { status: response.status });
  return data;
}

// The server's reason, readable. A refused body comes as FastAPI's list of errors: name the
// first one's field and say what was wrong ("anchor.text.h: Input should be greater than 0").
function readable(data, status) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  const first = Array.isArray(detail) ? detail[0] : null;
  if (!first || typeof first.msg !== "string") return `The server answered ${status}.`;
  const loc = (Array.isArray(first.loc) ? first.loc : []).map(String);
  if (loc[0] === "body") loc.shift();
  if (loc.length > 1 && (loc[0] === "ink" || loc[0] === "text")) loc.shift(); // which kind of mark
  const more = detail.length > 1 ? ` (and ${detail.length - 1} more)` : "";
  return `${loc.length ? `${loc.join(".")}: ` : ""}${first.msg}${more}`;
}

const RETRY_MS = 15_000; // after a failure (mini PC off or out of reach)

// Remember a request for a while; a failed one only briefly, so pages opened while the
// mini PC is unreachable do not each try again.
function cached(entry, ttl, fresh, start) {
  if (!fresh && entry && Date.now() - entry.at < ttl) return entry;
  const promise = start();
  const next = { at: Date.now(), promise };
  promise.catch(() => { next.at = Date.now() - ttl + Math.min(ttl, RETRY_MS); });
  return next;
}

// The worker sleeps when idle and forgets everything, so the list also goes to session storage.
async function studiedPages(fresh) {
  if (!fresh && !pagesRequest) {
    const { studied } = await chrome.storage.session.get("studied");
    if (studied && Date.now() - studied.at < PAGES_TTL_MS) pagesRequest = { at: studied.at, promise: Promise.resolve(studied.pages) };
  }
  const before = pagesRequest;
  pagesRequest = cached(pagesRequest, PAGES_TTL_MS, fresh, () => api("/api/study/urls"));
  if (pagesRequest !== before) {
    const { at, promise } = pagesRequest;
    promise.then((pages) => chrome.storage.session.set({ studied: { at, pages } })).catch(() => {});
  }
  return pagesRequest.promise;
}

const withoutHash = (url) => String(url || "").split("#")[0];

// The session for a page: same address, else same address without the #part. With more
// than one, the one last opened in the panel for this page, else the most recent.
async function sessionFor(url, fresh) {
  if (!/^(https?|file):/i.test(url || "")) return null;
  const pages = await studiedPages(fresh);
  const exact = pages.filter((page) => page.url === url);
  const same = exact.length ? exact : pages.filter((page) => withoutHash(page.url) === withoutHash(url));
  if (!same.length) return null;
  const { preferred = {} } = await chrome.storage.session.get("preferred");
  return same.find((page) => page.id === preferred[withoutHash(url)]) || same[0];
}

function marksOf(sessionId, fresh) {
  const entry = cached(marksRequests.get(sessionId), MARKS_TTL_MS, fresh,
    () => api(`/api/study/sessions/${encodeURIComponent(sessionId)}/marks`));
  marksRequests.set(sessionId, entry);
  return entry.promise;
}

// Strings go to the server as UTF-8: no cut between the halves of an emoji, and a lone
// half (some pages hold them) becomes U+FFFD.
const LONE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g;
const wellFormed = (value) => String(value).replace(LONE, "\ufffd");
function text(value, max) {
  const whole = String(value || "");
  let end = Math.min(max, whole.length);
  if (end > 0 && end < whole.length && /[\udc00-\udfff]/.test(whole[end]) && /[\ud800-\udbff]/.test(whole[end - 1])) end -= 1;
  return wellFormed(whole.slice(0, end));
}
// The heading above a marked passage, as marks.js found it: { text, level } or undefined.
function headingOf(value) {
  if (!value || typeof value.text !== "string" || !value.text.trim()) return undefined;
  return { text: text(value.text, 200), level: Number.isFinite(value.level) ? value.level : 0 };
}
const cleanStrings = (value) => JSON.parse(JSON.stringify(value || {}, (_key, item) => (typeof item === "string" ? wellFormed(item) : item)));

// The saved-copy viewer, one of this extension's own pages: copy.html?session=<id>.
const VIEWER = chrome.runtime.getURL("copy.html");
function viewerSession(sender) {
  if (!sender.url || !sender.url.startsWith(VIEWER) || sender.id !== chrome.runtime.id) return null;
  const id = new URL(sender.url).searchParams.get("session") || "";
  return /^[0-9a-f]{32}$/.test(id) ? { id } : null;
}

async function handle(message, sender) {
  // The session always comes from the sender's own address, never from the message: the
  // tab's page, or the viewer's ?session=. Ink is stored for the surface it came from,
  // unless the stroke names its own: one of the other surface, rubbed out where it was
  // shown by its text and brought back with undo, stays that surface's.
  const url = sender.tab && sender.tab.url;
  const viewer = viewerSession(sender);
  const named = message.mark && message.mark.anchor && message.mark.anchor.surface;
  const surface = named === "page" || named === "copy" ? named : viewer ? "copy" : "page";
  if (message.type === "marks:load") {
    const session = viewer || (await sessionFor(url, message.fresh));
    if (!session) return { session: null, marks: [] };
    return { session: { id: session.id }, marks: await marksOf(session.id, message.fresh) };
  }
  if (message.type === "marks:add") {
    const session = viewer || (await sessionFor(url, false));
    if (!session) throw new Error("This page has no study session.");
    const mark = message.mark || {};
    const body = mark.kind === "ink"
      ? { kind: "ink", quote: text(mark.quote, 1000), anchor: { ...cleanStrings(mark.anchor), surface }, color: mark.color } // the server checks the stroke
      : {
        kind: "text",
        quote: text(mark.quote, 5000),
        anchor: {
          prefix: text(mark.anchor && mark.anchor.prefix, 200),
          suffix: text(mark.anchor && mark.anchor.suffix, 200),
          heading: headingOf(mark.anchor && mark.anchor.heading), // for the mind map; left out when none
        },
        color: mark.color,
      };
    const path = `/api/study/sessions/${encodeURIComponent(session.id)}/marks`;
    let saved;
    try {
      saved = await api(path, { method: "POST", body });
    } catch (error) {
      // A stroke refused for a part of its anchor: the text and element parts only help to
      // find the place again, so send it once more with the document position and points.
      const refused = error.status >= 400 && error.status < 500 && ![401, 403, 404].includes(error.status);
      if (body.kind !== "ink" || !refused) throw error;
      const { text: _text, element: _element, ...bare } = body.anchor;
      saved = await api(path, { method: "POST", body: { ...body, anchor: bare } });
    }
    marksRequests.delete(session.id);
    // For the side panel, if it is open.
    chrome.runtime.sendMessage({ type: "marks:changed", sessionId: session.id, added: saved }).catch(() => {});
    return { mark: saved };
  }
  if (message.type === "marks:delete") {
    // The eraser and undo on the page. Only marks of the tab's own session.
    const session = viewer || (await sessionFor(url, false));
    if (!session) throw new Error("This page has no study session.");
    const id = Number(message.id);
    if (!Number.isInteger(id)) throw new Error("No such mark.");
    try {
      await api(`/api/study/sessions/${encodeURIComponent(session.id)}/marks/${id}`, { method: "DELETE" });
    } catch (error) {
      if (error.status !== 404) throw error; // already gone is fine
    }
    marksRequests.delete(session.id);
    chrome.runtime.sendMessage({ type: "marks:changed", sessionId: session.id, removed: id }).catch(() => {});
    return {};
  }
  return undefined;
}

const HANDLED = new Set(["marks:load", "marks:add", "marks:delete"]);

// Chrome can keep running this worker from an older version after the extension's folder
// was updated, while the panel and the page scripts are new: a 0.4.0 worker sent pen
// strokes as text marks, and the mini PC refused every one. The version here must be the
// manifest's (a test checks it); the panel and the page scripts ask for it, and the panel
// repairs a worker that answers with another version, or not at all.
const WORKER_VERSION = "0.6.6";
self.addEventListener("install", () => self.skipWaiting()); // a new worker takes over at once
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message && message.type === "worker:hello") {
    sendResponse({ ok: true, version: WORKER_VERSION });
    return false;
  }
  if (!message || !HANDLED.has(message.type)) return false;
  handle(message, sender).then(
    (reply) => sendResponse({ ok: true, ...reply }),
    (error) => sendResponse({ ok: false, error: error.message }),
  );
  return true; // answering later
});

// Single-page sites change the address without loading a new page: look again.
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (change.url) chrome.tabs.sendMessage(tabId, { type: "marks:refresh" }).catch(() => {});
});

// The keyboard shortcut for draw mode (Alt+Shift+D unless changed in chrome://extensions/shortcuts).
chrome.commands.onCommand.addListener((command, tab) => {
  if (command !== "toggle-draw" || !tab || tab.id == null) return;
  if ((tab.url || "").startsWith(VIEWER)) {
    chrome.runtime.sendMessage({ type: "viewer:draw", tabId: tab.id }).catch(() => {}); // the copy viewer
  } else {
    chrome.tabs.sendMessage(tab.id, { type: "ink:mode" }, { frameId: 0 }).catch(() => {});
  }
});
