// Side panel logic. It holds no API key and does no AI work: it sends the page text to the
// backend on the mini PC and shows what comes back. Sessions live on the mini PC, so the
// same list appears on every computer that points at it.

const $ = (id) => document.getElementById(id);
const views = { home: $("view-home"), session: $("view-session"), settings: $("view-settings") };
const DEFAULT_SERVER = "http://127.0.0.1:8765";
const POLL_MS = 1500;

let config = { server: "", token: "" };
let current = null;      // the session being shown
let pollTimer = null;
let pageUrl = "";        // address of the tab the panel sits next to

// ---------- backend ----------

// `pdf`: a Blob sent as is (a saved copy), instead of a JSON `body`.
async function api(path, { method = "GET", body, pdf } = {}) {
  let response;
  try {
    response = await fetch(config.server.replace(/\/+$/, "") + path, {
      method,
      headers: {
        "X-Companion": "1",
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(pdf ? { "Content-Type": "application/pdf" } : {}),
        ...(config.token ? { Authorization: `Bearer ${config.token}` } : {}),
      },
      body: pdf || (body ? JSON.stringify(body) : undefined),
    });
  } catch {
    throw new Error(`Cannot reach the mini PC at ${config.server}. Is it on, and is the address right?`);
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : `The server answered ${response.status}.`;
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

// ---------- the page next to the panel ----------

const VIEWER = chrome.runtime.getURL("copy.html"); // the saved-copy viewer
const isViewer = (url) => String(url || "").startsWith(VIEWER);

async function targetTab() {
  const tabs = await chrome.tabs.query({ currentWindow: true });
  const own = chrome.runtime.getURL("");
  const active = tabs.find((tab) => tab.active);
  if (active && (!(active.url || "").startsWith(own) || isViewer(active.url))) return active;
  // The panel was opened as a full tab: use the page that was in front before it.
  return tabs
    .filter((tab) => /^(https?|file):/.test(tab.url || "") || isViewer(tab.url))
    .sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0))[0];
}

// Runs inside the web page. Prefers the article body over menus and footers.
function readPage() {
  const main = document.querySelector("article, main, [role=main]");
  const root = main && main.innerText.trim().length > 1500 ? main : document.body;
  return {
    title: document.title,
    url: location.href,
    text: root ? root.innerText : "",
    selection: String(getSelection() || "").trim(),
    pdf: document.contentType === "application/pdf",
  };
}

const PDF_ADDRESS = /\.pdf($|[?#])/i;

async function capture() {
  const tab = await targetTab();
  if (!tab) throw new Error("Open the page you want to study first.");
  if (isViewer(tab.url)) throw new Error("This is the saved copy of a session you already have.");
  if (PDF_ADDRESS.test(tab.url || "")) return { pdf: true, tab, title: tab.title, url: tab.url, text: "", selection: "" };
  // Read every frame, not just the outer page: course players, e-learning sites and
  // embedded readers put the lesson inside an iframe, often from another site.
  let results;
  try {
    results = await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, func: readPage });
  } catch {
    try {
      results = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: readPage });
    } catch {
      throw new Error("The browser does not let extensions read this page.");
    }
  }
  const page = combineFrames(results);
  page.tab = tab;
  page.pdf = results.some((r) => r && r.frameId === 0 && r.result && r.result.pdf); // Chrome's PDF viewer
  return page;
}

// The outer page gives the title and address; the frame with the most text is the
// lesson. A selection counts from whichever frame it was made in.
function combineFrames(results) {
  const frames = results.filter((r) => r && r.result).map((r) => ({ ...r.result, top: r.frameId === 0 }));
  if (!frames.length) throw new Error("The browser does not let extensions read this page.");
  const top = frames.find((f) => f.top) || frames[0];
  const longest = frames.reduce((a, b) => (b.text.trim().length > a.text.trim().length ? b : a));
  const selected = frames.find((f) => f.selection);
  return {
    title: top.title || longest.title,
    url: top.url || longest.url,
    text: longest.text,
    selection: selected ? selected.selection : "",
  };
}

async function refreshPageCard() {
  const tab = await targetTab().catch(() => null);
  pageUrl = tab?.url || "";
  $("page-title").textContent = tab?.title || "No page";
}

// ---------- views ----------

function show(name) {
  for (const [key, element] of Object.entries(views)) element.hidden = key !== name;
  $("back").hidden = name === "home";
  $("open-settings").hidden = name === "settings";
  $("heading").textContent = name === "session" && current ? current.title : name === "settings" ? "Settings" : "Study Companion";
  $("notice").hidden = true;
  if (name !== "session") stopPolling();
}

function notify(message) {
  $("notice").textContent = message;
  $("notice").hidden = false;
}

function timeAgo(iso) {
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return new Date(iso).toLocaleDateString();
}

async function showHome() {
  current = null;
  show("home");
  const list = $("sessions");
  list.setAttribute("aria-busy", "true");
  await refreshPageCard();
  let sessions;
  try {
    sessions = await api("/api/study/sessions");
  } catch (error) {
    notify(error.message);
    return;
  }
  // Sessions for the page in front of you come first.
  sessions.sort((a, b) => (b.url === pageUrl) - (a.url === pageUrl));
  list.replaceChildren();
  for (const session of sessions) {
    const item = document.createElement("li");
    const open = document.createElement("button");
    open.className = "open";
    const title = document.createElement("strong");
    title.textContent = session.title;
    const meta = document.createElement("span");
    const state = session.status === "working" ? "writing… · " : session.status === "error" ? "stopped · " : "";
    meta.textContent = state + timeAgo(session.updated_at);
    if (session.url === pageUrl) {
      const here = document.createElement("span");
      here.className = "here";
      here.textContent = "this page · ";
      meta.prepend(here);
    }
    open.append(title, meta);
    open.title = "Open this session and go to its page";
    open.addEventListener("click", () => openSession(session.id, { page: true }));
    const only = document.createElement("button");
    only.className = "notes-only";
    only.textContent = "💬";
    only.title = "Open the conversation only, without going to the page";
    only.setAttribute("aria-label", `Open the conversation of ${session.title} without going to the page`);
    only.addEventListener("click", () => openSession(session.id));
    const remove = document.createElement("button");
    remove.className = "remove";
    remove.textContent = "✕";
    remove.title = "Delete this session";
    remove.setAttribute("aria-label", `Delete session ${session.title}`);
    remove.addEventListener("click", async () => {
      if (!confirm(`Delete "${session.title}"?`)) return;
      try { await api(`/api/study/sessions/${session.id}`, { method: "DELETE" }); } catch (error) { notify(error.message); }
      refreshPage(session); // its marks leave the page
      showHome();
    });
    item.append(open, only, remove);
    list.append(item);
  }
  $("no-sessions").hidden = sessions.length > 0;
  list.setAttribute("aria-busy", "false");
}

const KIND_LABEL = { overview: "Overview", deeper: "More detail", question: "Answer", add: "New part", mindmap: "Mind map" };

function openMindMap(sessionId, messageId) {
  chrome.tabs.create({ url: chrome.runtime.getURL(`mindmap.html#${sessionId}/${messageId}`) });
}

// A mind map message: a picture of the map (click for full size) and an outline.
function renderMindMapMessage(message, sessionId) {
  const box = document.createElement("div");
  let data;
  try {
    data = JSON.parse(message.content);
  } catch {
    box.textContent = "This mind map could not be read.";
    return box;
  }
  const thumb = document.createElement("button");
  thumb.type = "button";
  thumb.className = "mm-thumb";
  thumb.title = "Open full size";
  thumb.setAttribute("aria-label", `Open the mind map of ${data.central} full size`);
  thumb.append(MindMap.render(data));
  thumb.addEventListener("click", () => openMindMap(sessionId, message.id));
  const buttons = document.createElement("div");
  buttons.className = "mm-buttons";
  const open = Object.assign(document.createElement("button"), { type: "button", textContent: "Open full size" });
  open.addEventListener("click", () => openMindMap(sessionId, message.id));
  buttons.append(open);
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Outline";
  details.append(summary, MindMap.outline(data));
  box.append(thumb, buttons, details);
  return box;
}

function renderSession(session) {
  const firstRender = !current || current.id !== session.id;
  const hadMessages = current && current.id === session.id ? current.messages.length : 0;
  current = session;
  if (firstRender) {
    openMarks(session);
    openMap();
  }
  renderCopyRow();
  $("heading").textContent = session.title;
  $("session-link").textContent = session.url;
  $("session-link").href = /^(https?|file):/.test(session.url) ? session.url : "#";

  const box = $("messages");
  if (firstRender) box.replaceChildren();
  let level = 0;
  session.messages.forEach((message, index) => {
    if (message.role === "assistant" && message.kind === "deeper") level += 1;
    if (!firstRender && index < hadMessages) return; // already on screen
    const element = document.createElement("div");
    element.className = `message ${message.role}`;
    if (message.role === "assistant") {
      const kind = document.createElement("p");
      kind.className = "kind";
      kind.textContent = KIND_LABEL[message.kind] + (message.kind === "deeper" ? ` · level ${level}` : "");
      if (message.model) {
        const model = document.createElement("span");
        model.className = "model";
        model.textContent = ` · ${MODEL_NAMES[message.model] || message.model}${message.effort ? ` ${EFFORT_NAMES[message.effort] || message.effort}` : ""}`;
        kind.append(model);
      }
      element.append(kind);
    } else if (message.kind === "deeper" || message.kind === "add" || message.kind === "mindmap") {
      element.classList.add("step");
    }
    const body = document.createElement("div");
    body.className = "body";
    if (message.role === "assistant" && message.kind === "mindmap") {
      body.append(renderMindMapMessage(message, session.id));
    } else {
      body.innerHTML = renderMarkdown(message.content); // renderMarkdown escapes all HTML first
    }
    element.append(body);
    box.append(element);
    if (index >= hadMessages) element.scrollIntoView({ block: "start", behavior: firstRender ? "auto" : "smooth" });
  });

  const working = session.status === "working";
  $("working").hidden = !working;
  const lastAsk = session.messages[session.messages.length - 1];
  $("working-text").textContent = !session.messages.length
    ? "Reading the page…"
    : lastAsk && lastAsk.kind === "mindmap" ? "Building the mind map…" : "Writing…";
  $("session-error").hidden = session.status !== "error";
  $("session-error").textContent = session.error || "";
  $("deeper").disabled = working || !session.messages.some((m) => m.role === "assistant");
  $("add-screen").disabled = working;
  setMapButton();
  if (!firstRender && session.map && !mapState) loadMap(); // made meanwhile, perhaps on another computer
  $("ask").disabled = working;

  stopPolling();
  if (working) pollTimer = setTimeout(() => refreshSession(session.id), POLL_MS);
}

function stopPolling() {
  clearTimeout(pollTimer);
  pollTimer = null;
}

async function refreshSession(id) {
  if (!current || current.id !== id) return;
  try {
    renderSession(await api(`/api/study/sessions/${id}`));
  } catch (error) {
    notify(error.message);
    if (error.status === 404) return showHome();
    pollTimer = setTimeout(() => refreshSession(id), POLL_MS * 2); // the mini PC may be restarting
  }
}

// With `page`, also go to the session's page (its tab, if open) so its marks and ink show.
async function openSession(id, { page = false } = {}) {
  try {
    const session = await api(`/api/study/sessions/${id}`);
    if (page) await openPage(session).catch(() => null);
    current = null;
    show("session");
    renderSession(session);
  } catch (error) {
    notify(error.message);
  }
}

const canOpen = (url) => /^(https?|file):/i.test(url || "");

// ---------- surfaces: the live page and the saved copy ----------
// A session is read on its live page, or on its saved copy (copy.html, a PDF on the mini
// PC). A studied PDF has only the copy: Chrome's own PDF viewer takes no page scripts.

const viewerUrl = (session) => `${VIEWER}?session=${session.id}`;
const isPdfSession = (session) => session?.copy?.kind === "pdf";
const SURFACE_NAME = { page: "the page", copy: "the saved copy" };

// Which surface of the session a tab shows: "page", "copy", or null.
function surfaceOf(tab, session) {
  if (!tab || !session) return null;
  if (withoutHash(tab.url) === viewerUrl(session)) return "copy";
  if (!isPdfSession(session) && samePage(tab.url, session.url)) return "page";
  return null;
}

// Where the session opens: its page, or the copy when there is no page to go to.
const homeSurface = (session) => (isPdfSession(session) || (!canOpen(session.url) && session.copy) ? "copy" : "page");

async function openCopy(session) {
  if (!session.copy) return null;
  const tabs = await chrome.tabs.query({ currentWindow: true });
  const open = tabs.find((tab) => withoutHash(tab.url) === viewerUrl(session));
  if (open) {
    if (!open.active) await chrome.tabs.update(open.id, { active: true });
    return open;
  }
  return chrome.tabs.create({ url: viewerUrl(session), active: true });
}

// Bring the session's page to the front: its tab in this window if it is open, else a new
// tab. Its marks and ink are painted there by marks.js and ink.js. A studied PDF opens in
// the copy viewer.
async function openPage(session) {
  if (homeSurface(session) === "copy") return openCopy(session);
  if (!canOpen(session.url)) return null;
  // The page shows this session's marks even if it has others too.
  const { preferred = {} } = await chrome.storage.session.get("preferred");
  preferred[withoutHash(session.url)] = session.id;
  await chrome.storage.session.set({ preferred });
  const tabs = await chrome.tabs.query({ currentWindow: true });
  const open = tabs.find((tab) => tab.url === session.url) || tabs.find((tab) => samePage(tab.url, session.url));
  if (open) {
    if (!open.active) await chrome.tabs.update(open.id, { active: true });
    return open;
  }
  return chrome.tabs.create({ url: session.url, active: true });
}

async function study(selectionOnly) {
  $("study-page").disabled = true;
  try {
    const page = await capture();
    if (page.pdf) {
      if (selectionOnly) throw new Error("A PDF is studied whole. Then select passages in its copy to mark them or ask about them.");
      return await studyPdf(page.tab);
    }
    const text = selectionOnly ? page.selection : page.text;
    if (selectionOnly && !text) throw new Error("Select some text on the page first.");
    const session = await api("/api/study/sessions", { method: "POST", body: { title: page.title, url: page.url, text } });
    current = null;
    show("session");
    renderSession(session);
    if (await autoCopy()) saveCopy(session, page.tab); // while you are on the page (and signed in)
  } catch (error) {
    notify(error.message);
  } finally {
    $("study-page").disabled = false;
  }
}

// ---------- saved copies ----------

const RELOAD_HINT = "Open chrome://extensions, press the reload arrow on the Study Companion card, then reload the pages you have open.";

// An unpacked extension's pages are read from disk every time, but its manifest (version,
// permissions, the scripts that run on pages) only when it is reloaded. After a `git pull`
// without that reload the panel is new and the rest is old: no pen on the page, no copies.
async function warnIfNotReloaded() {
  try {
    const onDisk = await (await fetch(chrome.runtime.getURL("manifest.json"), { cache: "no-store" })).json();
    const running = chrome.runtime.getManifest().version;
    if (onDisk.version === running) return;
    $("stale").textContent = `Study Companion ${onDisk.version} is in its folder, but Chrome is still running ${running}. ${RELOAD_HINT}`;
    $("stale").hidden = false;
  } catch {} // nothing to compare with: say nothing
}

// The background worker's own version ("" when it is too old to answer, or not there).
async function workerVersion() {
  try {
    const reply = await chrome.runtime.sendMessage({ type: "worker:hello" });
    return (reply && reply.version) || "";
  } catch {
    return "";
  }
}

// Chrome can keep an old background worker after the extension was updated and reloaded
// (seen with 0.4.0 under 0.6.2: text marks worked, every pen stroke was refused). Ask the
// worker which version it is; if it is not this one, have Chrome fetch it again, then once
// per version drop its registration and reload the extension, and if it is still old, say
// what to do by hand.
async function repairWorker() {
  const running = chrome.runtime.getManifest().version;
  const registrations = async () => {
    try {
      return await navigator.serviceWorker.getRegistrations();
    } catch {
      return [];
    }
  };
  // Chrome does not always answer these calls for an extension's worker: never wait long.
  const briefly = (promise) => Promise.race([promise.catch(() => {}), sleep(4000)]);
  let worker = await workerVersion();
  if (worker === running) {
    const { workerRepaired } = await chrome.storage.local.get("workerRepaired");
    if (workerRepaired) {
      await chrome.storage.local.remove("workerRepaired");
      $("stale").textContent = "Study Companion finished updating itself. Reload the pages you have open before you mark or draw on them.";
      $("stale").hidden = false;
    }
    return;
  }
  await briefly(Promise.all((await registrations()).map((registration) => registration.update())));
  for (let i = 0; i < 6 && worker !== running; i += 1) {
    await sleep(500);
    worker = await workerVersion();
  }
  if (worker === running) return;
  const { workerRepair } = await chrome.storage.local.get("workerRepair");
  if (workerRepair !== running) {
    await chrome.storage.local.set({ workerRepair: running, workerRepaired: true });
    await briefly(Promise.all((await registrations()).map((registration) => registration.unregister())));
    chrome.runtime.reload(); // closes this panel; the next time it opens it checks again
    return;
  }
  $("stale").textContent =
    `Chrome is still running an old part of Study Companion (its background worker${worker ? `, ${worker}` : ""}) under version ${running}, ` +
    "so pen strokes cannot be saved. At chrome://extensions, press the reload arrow on the Study Companion card. If this message " +
    "is still here afterwards, remove Study Companion there and load its \"extension\" folder again with \"Load unpacked\", then " +
    "enter the mini PC's address here once more. Your sessions, marks and drawings are on the mini PC and stay.";
  await chrome.storage.local.remove("workerRepaired");
  $("stale").hidden = false;
}

const MAX_COPY_BYTES = 60_000_000;
let copySaving = new Set(); // session ids
const autoCopy = async () => (await chrome.storage.local.get("autoCopy")).autoCopy !== false;

// Print the tab to PDF, the way Chrome's "Save as PDF" does, through the debugger API.
// Chrome shows "Study Companion started debugging this browser" until it is done. The whole
// page is printed: boxes that scroll by themselves and frames are opened out for the moment
// of printing (see unfold). { pdf, note }: `note` says when the copy holds less than that.
async function printTab(tabId) {
  const target = { tabId };
  // No debugger API: Chrome still runs the extension as it was before this version was
  // pulled (the files are new, the permissions are the old ones) until it is reloaded.
  if (!chrome.debugger) throw new Error(`the extension has to be reloaded first. ${RELOAD_HINT}`);
  try {
    await chrome.debugger.attach(target, "1.3");
  } catch (error) {
    throw new Error(`Chrome does not let the extension print this page (${error.message}).`);
  }
  // The address without its #part (a page may change that as it is scrolled through).
  const address = async () => ((await chrome.tabs.get(tabId).catch(() => null))?.url || "").split("#")[0];
  const started = await address();
  try {
    const run = { tabId, token: crypto.randomUUID() };
    let pdf = null;
    let note = "";
    try {
      if (await unfold(run)) pdf = await printPdf(target);
    } catch (error) {
      if (!(await chrome.tabs.get(tabId).catch(() => null))) throw new Error("the tab was closed.");
      note = "Parts of the page that scroll by themselves could not be opened out, so the copy holds what they showed on screen.";
    } finally {
      await fold(run);
    }
    if (pdf && pdf.size > MAX_COPY_BYTES) {
      pdf = null;
      note = "The whole page printed to more than 60 MB, so the copy holds only what its scrolling parts and frames showed on screen.";
    }
    if (!pdf) pdf = await printPdf(target);
    // Opening the page out takes a moment: a tab that went to another page meanwhile is not
    // copied for this one.
    const now = await address();
    if (!now) throw new Error("the tab was closed.");
    if (now !== started) throw new Error("the tab went to another page while the copy was made.");
    return { pdf, note };
  } finally {
    await chrome.debugger.detach(target).catch(() => {});
  }
}

async function printPdf(target) {
  const { data } = await chrome.debugger.sendCommand(target, "Page.printToPDF", {
    printBackground: true,
    preferCSSPageSize: true,
    transferMode: "ReturnAsBase64",
  });
  return (await fetch(`data:application/pdf;base64,${data}`)).blob();
}

// ---------- the whole page in the copy ----------

// Chrome prints only what shows inside a box that scrolls by itself (a course site whose
// lesson scrolls inside the window, under a fixed header) or inside a frame, so the copy
// held the outer frame and the first screenful. For the moment of printing, in your tab:
// every such box, in every frame, grows to its content; each frame is made as tall as its
// page, the innermost first; bars fixed to the window are printed once. Then all of it is
// put back. The changes are one style sheet per document (and shadow root) and one
// attribute on the elements they touch, so putting back is removing them, and the scroll
// positions as they were. The window keeps its size and its screen styles: a page that
// redraws itself for a narrow window or for print (a side bar it folds away and remembers)
// is not shown either. Frames get a fixed width that fits a printed sheet, and are measured
// at it.

// A promise, or `fallback` after `ms`: a frame that does not answer does not stop the copy.
const within = (promise, ms, fallback = []) => Promise.race([promise.catch(() => fallback), sleep(ms).then(() => fallback)]);

async function inFrameIds(tabId, frameIds, func, args) {
  if (!frameIds.length) return [];
  return chrome.scripting.executeScript({ target: { tabId, frameIds }, func, args }).catch(() => []);
}

// Opens the page out; false when nothing needed it (the page prints as it always did).
async function unfold(run) {
  const { tabId, token } = run;
  const looked = (await within(inFrames(tabId, unfoldFrame, ["look", token]), 5000)).filter((frame) => frame && frame.result);
  run.looked = looked;
  if (!looked.some((frame) => frame.result.need)) return false;
  await within(inFrames(tabId, unfoldFrame, ["load", token]), 12000);
  // The outer frames first: a frame's width is set by the one round it.
  const deepest = Math.max(0, ...looked.map((frame) => frame.result.depth));
  for (let depth = 0; depth <= deepest; depth += 1) {
    const ids = looked.filter((frame) => frame.result.depth === depth).map((frame) => frame.frameId);
    await within(inFrameIds(tabId, ids, unfoldFrame, ["open", token]), 5000);
  }
  // Each frame tells its parent how tall it is, the innermost first.
  for (let depth = deepest; depth >= 1; depth -= 1) {
    const ids = looked.filter((frame) => frame.result.depth === depth).map((frame) => frame.frameId);
    await within(inFrameIds(tabId, ids, unfoldFrame, ["report", token]), 5000);
  }
  await within(inFrameIds(tabId, [0], unfoldFrame, ["settle", token]), 5000);
  await within(inFrames(tabId, unfoldFrame, ["pin", token]), 5000);
  return true;
}

// Puts the page back, whatever happened before. Safe to call more than once. The outer
// frames first: a frame scrolls back to where it was once it has its own size again.
async function fold(run) {
  if (!run.looked) return;
  const deepest = Math.max(0, ...run.looked.map((frame) => frame.result.depth));
  for (let depth = 0; depth <= deepest; depth += 1) {
    const ids = run.looked.filter((frame) => frame.result.depth === depth).map((frame) => frame.frameId);
    await within(inFrameIds(run.tabId, ids, unfoldFrame, ["restore", run.token]), 5000);
  }
  await within(inFrames(run.tabId, unfoldFrame, ["restore", run.token]), 5000); // any other frame
}

// Runs in every frame of the tab, one step at a time; what it changed is kept on the frame's
// extension side (globalThis here is the extension's, not the page's) until "restore".
async function unfoldFrame(step, token) {
  const ATTR = "data-study-companion-unfold";
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const instant = (el, top, left) => el.scrollTo({ top, left, behavior: "instant" });

  // Every element of the document, inside shadow roots too, but not the extension's own.
  const shadowOf = (el) => {
    try {
      return (globalThis.chrome && chrome.dom && chrome.dom.openOrClosedShadowRoot(el)) || el.shadowRoot;
    } catch {
      return el.shadowRoot;
    }
  };
  function elements() {
    const out = [];
    const roots = [document];
    const skip = { acceptNode: (n) => (n.localName.startsWith("study-companion-") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT) };
    while (roots.length) {
      const walker = document.createTreeWalker(roots.pop(), NodeFilter.SHOW_ELEMENT, skip);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        out.push(n);
        const shadow = shadowOf(n);
        if (shadow) roots.push(shadow);
      }
    }
    return out;
  }
  // The box an element is laid out in: its slot, its parent, or its shadow root's host.
  const up = (el) => el.assignedSlot || el.parentElement || (el.parentNode && el.parentNode.host) || null;
  const docHeight = () => Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const tall = () => window !== window.parent && innerHeight >= 100 && innerWidth >= 100 && docHeight() > innerHeight + 4;

  function restore() {
    const S = globalThis.__studyCompanionUnfold;
    if (!S) return false;
    delete globalThis.__studyCompanionUnfold;
    removeEventListener("message", S.onMessage, true);
    for (const style of S.styles.values()) style.remove();
    for (const el of S.marks.keys()) el.removeAttribute(ATTR);
    for (const spacer of S.spacers) spacer.remove();
    // Copies the page made meanwhile of what we marked (a framework that re-renders).
    for (const el of elements()) {
      if (!el.hasAttribute(ATTR)) continue;
      if (el.localName === "style" || /\bspacer\b/.test(el.getAttribute(ATTR))) el.remove();
      else el.removeAttribute(ATTR);
    }
    for (const [img, value] of S.lazy) img.setAttribute("loading", value);
    for (const [el, top, left] of S.scrolled) if (el.isConnected) instant(el, top, left);
    window.scrollTo({ left: S.win[0], top: S.win[1], behavior: "instant" });
    // The page's own scripts saw the window change size and its boxes grow while it was
    // opened out (a list that draws only the rows in view, a box sized by script): they
    // look again now that it is back.
    if (S.changed || S.boxes.length) {
      for (const [el] of S.scrolled) if (el.isConnected) el.dispatchEvent(new Event("scroll"));
      dispatchEvent(new Event("resize"));
    }
    return true;
  }
  if (step === "restore") return restore();

  let S = globalThis.__studyCompanionUnfold;

  // Does it scroll its content (or cut it, being big), up and down?
  function scrolls(el) {
    if (S.marks.get(el)?.has("box")) return false;
    const excess = el.scrollHeight - el.clientHeight;
    if (excess <= 4 || el.clientHeight < 24) return false;
    if (/^(textarea|select|input|iframe|frame|object|embed|video|audio|canvas|img|svg)$/.test(el.localName)) return false;
    const style = getComputedStyle(el);
    const y = style.overflowY;
    const cut = y === "hidden" || y === "clip";
    const root = document.documentElement;
    if (el === root) return cut; // the window's own scrolling prints anyway
    if (el === document.body && getComputedStyle(root).overflowY === "visible") return cut;
    if (!cut && !/^(auto|scroll|overlay)$/.test(y)) return false;
    // A hidden overflow is mostly a design detail (a cropped picture, a clamped teaser, a
    // carousel): on a page whose window scrolls, it stays. Where the window does not scroll
    // (an app shell), a big box, or one scrolled by script, is opened out.
    if (cut && el !== document.body && (S.windowScrolls || !(el.scrollTop > 0 || (el.clientHeight >= innerHeight * 0.4 && el.clientWidth >= innerWidth * 0.3)))) return false;
    // A slider or carousel scrolls sideways: it stays as it is.
    if (el.scrollWidth > el.clientWidth + 4 && style.overflowX !== "visible" && excess < el.clientHeight * 0.5) return false;
    return true;
  }

  const CSS_TEXT = () => {
    const a = `[${ATTR}~=`;
    const rules = [
      `${a}box], ${a}up] { overflow: visible !important; height: auto !important; max-height: none !important; contain: none !important; }`,
      `${a}col] { flex-basis: auto !important; flex-shrink: 0 !important; }`,
      `${a}fixed], ${a}pin] { position: absolute !important; }`,
      `${a}nobottom] { bottom: auto !important; }`,
      `${a}hide] { display: none !important; }`,
      `${a}frame] { position: absolute !important; top: auto !important; right: auto !important; bottom: auto !important; left: auto !important;
        box-sizing: border-box !important; max-height: none !important; min-height: 0 !important; max-width: none !important; }`,
      `${a}spacer] { display: block !important; flex: none !important; margin: 0 !important; padding: 0 !important; border: 0 !important; }`,
    ];
    for (const { id, outer, width, margins } of S.frames.values()) {
      rules.push(`${a}${id}] { width: ${width}px !important; box-sizing: border-box !important; }`);
      if (outer == null) continue;
      rules.push(`${a}${id}] { height: ${outer}px !important; }`);
      rules.push(`${a}${id}s] { height: ${outer + margins}px !important; }`);
    }
    return rules.join("\n");
  };
  function restyle() {
    for (const style of S.styles.values()) style.textContent = CSS_TEXT();
  }
  function mark(el, tokens) {
    const root = el.getRootNode();
    if (!S.styles.has(root)) {
      const style = document.createElement("style");
      style.setAttribute(ATTR, "");
      style.textContent = CSS_TEXT();
      (root === document ? document.head || document.documentElement : root).append(style);
      S.styles.set(root, style);
    }
    let set = S.marks.get(el);
    if (!set) S.marks.set(el, (set = new Set()));
    for (const t of tokens) set.add(t);
    el.setAttribute(ATTR, [...set].join(" "));
  }
  // What else must change for an element to grow: out of the window's fixed layer, no
  // bottom edge pinned, not shrunk by a column of a flexbox.
  function layoutTokens(el, style) {
    const tokens = [];
    if (style.position === "fixed") tokens.push("fixed");
    if ((style.position === "fixed" || style.position === "absolute") && style.top !== "auto") tokens.push("nobottom");
    const parent = up(el);
    if (parent) {
      const outer = getComputedStyle(parent);
      if (/flex/.test(outer.display) && outer.flexDirection.startsWith("column")) tokens.push("col");
    }
    return tokens;
  }
  // The element and everything round it grow.
  function growFrom(el) {
    for (let a = up(el); a; a = up(a)) {
      if (S.marks.get(a)?.has("up") || S.marks.get(a)?.has("box")) continue;
      mark(a, ["up", ...layoutTokens(a, getComputedStyle(a))]);
    }
    S.changed = true;
  }
  // A frame grows to the height of its page. Chrome prints a frame taller than a sheet over
  // the next sheets, but goes on with what follows it after the first one, over it: so the
  // frame is lifted out of the flow, where it stands, and an empty block as tall as the frame
  // takes its place.
  function growFrame(frame, height) {
    if (!(height > 0)) return;
    const known = S.frames.get(frame);
    const id = known ? known.id : `f${S.frames.size + 1}`;
    const style = getComputedStyle(frame);
    const px = (value) => parseFloat(value) || 0;
    const inner = Math.min(Math.ceil(height), 200000);
    const outer = inner + px(style.borderTopWidth) + px(style.borderBottomWidth) + px(style.paddingTop) + px(style.paddingBottom);
    S.frames.set(frame, {
      id, inner, outer,
      width: known ? known.width : frame.getBoundingClientRect().width, // as it is in the flow
      margins: px(style.marginTop) + px(style.marginBottom),
    });
    if (!known || known.outer == null) {
      const spacer = document.createElement("div");
      frame.after(spacer);
      mark(spacer, ["spacer", `${id}s`]);
      S.spacers.push(spacer);
    }
    mark(frame, ["frame", id]);
    growFrom(frame);
    restyle();
  }
  // Frames of this site whose page is taller than they are, measured from here: this also
  // reaches the ones the extension cannot run in (about:blank, srcdoc).
  function sameOriginFrames() {
    const out = [];
    for (const frame of elements()) {
      if (frame.localName !== "iframe" || frame.clientHeight < 100 || frame.clientWidth < 100) continue;
      let doc = null;
      try {
        doc = frame.contentDocument;
      } catch {}
      if (!doc || !doc.documentElement) continue;
      const height = Math.max(doc.documentElement.scrollHeight, doc.body ? doc.body.scrollHeight : 0);
      if (height > (S.frames.get(frame)?.inner || frame.clientHeight) + 4) out.push([frame, height]);
    }
    return out;
  }
  // Every frame gets a fixed width before the page inside is measured, so it is as tall at
  // print as it was measured. In the window, one that is wider than a printed sheet allows
  // (Letter at Chrome's margins, 739 px) is narrowed in proportion, but not below 480 px.
  function fixWidths() {
    const sheet = 739;
    for (const frame of elements()) {
      if (frame.localName !== "iframe" || S.frames.has(frame)) continue;
      const width = frame.getBoundingClientRect().width;
      if (width < 100 || frame.getBoundingClientRect().height < 100) continue;
      const fits = S.depth > 0 || innerWidth <= sheet ? width : Math.min(width, Math.max(480, Math.round((width * sheet) / innerWidth)));
      const id = `f${S.frames.size + 1}`;
      S.frames.set(frame, { id, width: fits, inner: null, outer: null, margins: 0 });
      mark(frame, [id]);
    }
    restyle();
  }
  function open() {
    for (let pass = 0; pass < 4; pass += 1) {
      const found = elements().filter(scrolls);
      if (!found.length) return;
      for (const box of found) {
        mark(box, ["box", ...layoutTokens(box, getComputedStyle(box))]);
        growFrom(box);
      }
    }
  }

  if (step === "look") {
    restore(); // a run that was cut short
    S = globalThis.__studyCompanionUnfold = {
      token, marks: new Map(), styles: new Map(), frames: new Map(), spacers: [], lazy: [], scrolled: [], win: [scrollX, scrollY], changed: false,
    };
    // Whether the window itself scrolls: its overflow is the root's, or the body's when the
    // root leaves it visible.
    const root = getComputedStyle(document.documentElement).overflowY;
    const viewport = root === "visible" && document.body ? getComputedStyle(document.body).overflowY : root;
    S.windowScrolls = !/^(hidden|clip)$/.test(viewport) && (document.scrollingElement || document.documentElement).scrollHeight > innerHeight + 4;
    const all = elements();
    for (const el of all) if (el.scrollTop || el.scrollLeft) S.scrolled.push([el, el.scrollTop, el.scrollLeft]);
    S.boxes = all.filter(scrolls);
    for (const box of S.boxes) if (!S.scrolled.some(([el]) => el === box)) S.scrolled.push([box, box.scrollTop, box.scrollLeft]);
    S.tall = tall();
    S.need = S.boxes.length > 0 || S.tall;
    // A frame inside says how tall it is; the parent finds which of its frames it is by
    // the window the message came from (a frame of another site cannot be reached otherwise).
    S.onMessage = (event) => {
      const data = event.data;
      if (!data || typeof data !== "object" || data.studyCompanionUnfold !== token || !event.source) return;
      const frame = elements().find((el) => el.localName === "iframe" && el.contentWindow === event.source);
      if (frame) growFrame(frame, Number(data.height));
    };
    addEventListener("message", S.onMessage, true);
    S.need = S.need || sameOriginFrames().length > 0;
    let depth = 0;
    for (let w = window; w !== w.parent; w = w.parent) depth += 1;
    S.depth = depth;
    return { depth, need: S.need, boxes: S.boxes.length };
  }
  if (!S || S.token !== token) return null;

  if (step === "load") {
    if (!S.need) return null;
    // Lazy pictures load now; content that loads as you scroll is scrolled through once.
    for (const img of elements()) {
      if (img.localName !== "img" || (img.getAttribute("loading") || "").toLowerCase() !== "lazy") continue;
      S.lazy.push([img, img.getAttribute("loading")]);
      img.setAttribute("loading", "eager");
    }
    const deadline = Date.now() + 6000;
    const scrollers = [...S.boxes];
    if (S.tall) scrollers.push(document.scrollingElement || document.documentElement);
    for (const box of scrollers) {
      const stride = Math.max(200, box.clientHeight * 0.9);
      for (let y = 0, n = 0; y < box.scrollHeight && n < 60 && Date.now() < deadline; y += stride, n += 1) {
        instant(box, y, box.scrollLeft);
        await sleep(60);
      }
    }
    for (const [el, top, left] of S.scrolled) instant(el, top, left);
    window.scrollTo({ left: S.win[0], top: S.win[1], behavior: "instant" });
    const pictures = elements().filter((el) => el.localName === "img");
    for (const until = Date.now() + 4000; Date.now() < until && pictures.some((img) => !img.complete);) await sleep(100);
    return null;
  }

  if (step === "open") {
    fixWidths();
    open();
    return S.marks.size;
  }

  // Wait for the frames inside to say how tall they are, then grow what holds them.
  await sleep(150);
  for (const [frame, height] of sameOriginFrames()) growFrame(frame, height);
  open();

  if (step === "report") {
    const height = docHeight();
    if (innerHeight >= 100 && innerWidth >= 100 && height > innerHeight + 4) {
      window.parent.postMessage({ studyCompanionUnfold: token, height }, "*");
      S.changed = true;
    }
    return height;
  }

  if (step === "pin") {
    if (!S.changed) return null;
    // Bars fixed to the window would print on every page, over the text: printed once at
    // the top instead, and those at the bottom (cookie notices, players' controls) not.
    for (const el of elements()) {
      if (S.marks.has(el) || getComputedStyle(el).position !== "fixed") continue;
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      mark(el, [box.top < innerHeight / 2 ? "pin" : "hide"]);
    }
    return null;
  }
  return null; // "settle"
}

async function waitLoaded(tabId, wait = 30000) {
  const until = Date.now() + wait;
  while (Date.now() < until) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return false;
    if (tab.status === "complete") return true;
    await sleep(300);
  }
  return false;
}

// A copy of the session's page, printed from your own tab (where you are signed in) and
// kept on the mini PC. Goes to the page first if it is not in front.
async function saveCopy(session, tab = null) {
  if (copySaving.has(session.id) || isPdfSession(session)) return;
  copySaving.add(session.id);
  renderCopyRow();
  try {
    if (!tab) {
      const front = await targetTab().catch(() => null);
      tab = surfaceOf(front, session) === "page" ? front : await openPage(session);
      if (!tab) throw new Error("This session has no web page to copy.");
      if (!(await waitLoaded(tab.id))) throw new Error("The page did not finish loading.");
      await sleep(800); // late content
    }
    const { pdf, note } = await printTab(tab.id);
    if (pdf.size > MAX_COPY_BYTES) throw new Error("The page printed to more than 60 MB.");
    const saved = await api(`/api/study/sessions/${session.id}/copy?kind=print`, { method: "PUT", pdf });
    if (current?.id === session.id) current.copy = saved.copy;
    if (note) notify(`Copy saved. ${note}`);
  } catch (error) {
    notify(`No copy saved: ${error.message}`);
  } finally {
    copySaving.delete(session.id);
    renderCopyRow();
  }
}

function renderCopyRow() {
  const session = current;
  if (!session) return;
  const saving = copySaving.has(session.id);
  const copy = session.copy;
  const sizeText = copy ? ` (${copy.bytes >= 1e6 ? `${(copy.bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(copy.bytes / 1000))} kB`})` : "";
  $("copy-info").textContent = saving
    ? "Saving a copy of the page…"
    : isPdfSession(session)
      ? `The PDF is kept on the mini PC${sizeText}.`
      : copy
        ? `Copy of the page saved ${new Date(copy.saved_at).toLocaleString()}${sizeText}.`
        : "No saved copy of the page yet.";
  $("open-copy").hidden = !copy;
  $("open-copy").textContent = isPdfSession(session) ? "Open the PDF" : "Open saved copy";
  $("save-copy").hidden = isPdfSession(session) || !canOpen(session.url);
  $("save-copy").textContent = copy ? "Save again" : "Save a copy now";
  $("save-copy").disabled = saving;
}

// Fetch a PDF from its address (with your cookies), read its text with PDF.js, make a
// session of it, and keep the PDF itself as the session's copy.
async function pdfText(bytes) {
  const pdfjs = await import(chrome.runtime.getURL("vendor/pdfjs/pdf.min.mjs"));
  pdfjs.GlobalWorkerOptions.workerSrc = chrome.runtime.getURL("vendor/pdfjs/pdf.worker.min.mjs");
  const doc = await pdfjs.getDocument({
    data: bytes,
    isEvalSupported: false,
    cMapUrl: chrome.runtime.getURL("vendor/pdfjs/cmaps/"),
    cMapPacked: true,
    standardFontDataUrl: chrome.runtime.getURL("vendor/pdfjs/standard_fonts/"),
  }).promise;
  try {
    const parts = [];
    for (let n = 1; n <= doc.numPages; n += 1) {
      const content = await (await doc.getPage(n)).getTextContent();
      parts.push(content.items.map((item) => (item.str || "") + (item.hasEOL ? "\n" : "")).join(""));
    }
    const meta = await doc.getMetadata().catch(() => null);
    return { text: parts.join("\n\n"), title: (meta?.info?.Title || "").trim() };
  } finally {
    doc.destroy();
  }
}

async function studyPdf(tab) {
  notify("Reading the PDF…");
  let response;
  try {
    response = await fetch(tab.url, { credentials: "include" });
  } catch {
    throw new Error(/^file:/i.test(tab.url)
      ? "Chrome does not let the extension read this file. Turn on “Allow access to file URLs” for Study Companion in chrome://extensions."
      : "Could not download this PDF.");
  }
  if (!response.ok) throw new Error(`Could not download this PDF (the site answered ${response.status}).`);
  const pdf = await response.blob();
  if (pdf.size > MAX_COPY_BYTES) throw new Error("This PDF is over 60 MB.");
  const bytes = new Uint8Array(await pdf.arrayBuffer());
  if (String.fromCharCode(...bytes.slice(0, 5)) !== "%PDF-") throw new Error("This address did not give a PDF.");
  const { text, title } = await pdfText(bytes);
  if (!text.trim()) throw new Error("This PDF has no text to read: it may be scanned pages.");
  const name = decodeURIComponent((new URL(tab.url).pathname.split("/").pop() || "").replace(/\.pdf$/i, ""));
  const session = await api("/api/study/sessions", { method: "POST", body: { title: title || name || tab.title || "PDF", url: tab.url, text } });
  const saved = await api(`/api/study/sessions/${session.id}/copy?kind=pdf`, { method: "PUT", pdf });
  session.copy = saved.copy;
  $("notice").hidden = true;
  current = null;
  show("session");
  renderSession(session);
  await chrome.tabs.create({ url: viewerUrl(session), index: tab.index + 1, active: true });
  return session;
}

async function sendTurn(kind, text = "") {
  if (!current) return;
  let quote = "";
  if (kind === "question" && askQuote) {
    quote = askQuote.slice(0, 8000); // "Ask" on a mark
  } else if (kind === "question") {
    // A selection counts as "the passage I mean" only if it is on the page being studied,
    // or on its saved copy.
    const tab = await targetTab().catch(() => null);
    if (surfaceOf(tab, current) === "copy") {
      const [state] = await pageState(tab, current);
      quote = (state?.selection || "").slice(0, 8000);
    } else {
      const page = await capture().catch(() => null);
      if (page && !page.pdf && page.url === current.url) quote = page.selection.slice(0, 8000);
    }
  }
  try {
    const session = await api(`/api/study/sessions/${current.id}/turns`, { method: "POST", body: { kind, text, quote } });
    $("notice").hidden = true;
    if (kind === "question") clearAsk();
    renderSession(session);
    return true;
  } catch (error) {
    notify(error.message);
    if (error.status === 409) refreshSession(current.id); // another computer got there first
    return false;
  }
}

// ---------- marks ----------
// marks.js paints the marks on the page and adds new ones (through background.js). Here
// the open session lists them: click one to scroll the page to it, add a note, ask about
// it, change its colour or delete it. The panel asks the page which marks it found.

const MARK_COLORS = ["yellow", "green", "blue", "pink"];
let marks = []; // the open session's marks
let markStatus = { onPage: false, ready: false, found: [] };
let editing = null; // { id, draft } while a note is being written
let askQuote = ""; // the marked passage the next question is about
let statusTimer = null;
let renderTimer = null;
let drawOn = false; // draw mode on the session's page
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const withoutHash = (url) => String(url || "").split("#")[0];
const samePage = (a, b) => Boolean(a && b) && (a === b || withoutHash(a) === withoutHash(b));

// Runs `func` in every frame of the tab (or the top frame, if some frames refuse).
async function inFrames(tabId, func, args = []) {
  try {
    return await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func, args });
  } catch {
    try {
      return await chrome.scripting.executeScript({ target: { tabId }, func, args });
    } catch {
      return [];
    }
  }
}

// marks.js and ink.js are declared for every page, but tabs that were open before the
// extension was installed or reloaded do not have them yet.
async function ensureMarker(tabId) {
  const frames = await inFrames(tabId, () => ({
    marks: Boolean(globalThis.__studyCompanionMarks?.alive()),
    ink: Boolean(globalThis.__studyCompanionInk?.alive()),
  }));
  const missing = frames.filter((frame) => !frame.result?.marks).map((frame) => frame.frameId);
  try {
    if (missing.length) {
      await chrome.scripting.insertCSS({ target: { tabId, frameIds: missing }, files: ["marks.css"] });
      await chrome.scripting.executeScript({ target: { tabId, frameIds: missing }, files: ["marks.js"] });
    }
    const top = frames.find((frame) => frame.frameId === 0);
    if (top && !top.result?.ink) await chrome.scripting.executeScript({ target: { tabId, frameIds: [0] }, files: ["ink.js"] });
  } catch {
    // a frame that does not let extensions in
  }
}

// What the page (or the copy) found of this session's marks: one state per frame.
async function pageState(tab, session) {
  if (surfaceOf(tab, session) === "copy") {
    // The viewer is an extension page: it answers messages instead of running scripts.
    const state = await chrome.runtime.sendMessage({ type: "viewer:state", sessionId: session.id }).catch(() => null);
    return state ? [state] : [];
  }
  const frames = await inFrames(tab.id, () => {
    const marks = globalThis.__studyCompanionMarks?.state() || null;
    const ink = globalThis.__studyCompanionInk?.state() || null;
    return marks ? { ...marks, ink } : null;
  });
  return frames.map((frame) => frame.result).filter(Boolean);
}

// Wait until the session's page or copy (just opened, perhaps still loading) shows its marks.
async function pageReady(tabId, session, wait = 20000) {
  const until = Date.now() + wait;
  let nudged = false;
  while (Date.now() < until) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return false;
    if (tab.status === "complete") {
      const states = await pageState(tab, session);
      if (states.some((state) => state.sessionId === session.id && state.ink)) return true;
      if (!nudged && surfaceOf(tab, session) === "page") {
        nudged = true; // not there yet: add the scripts if missing, and load the session afresh
        await ensureMarker(tabId);
        await refreshPage(session, { prefer: true });
      }
    }
    await sleep(300);
  }
  return false;
}

// The session's page or copy in front, ready: { tab, surface }, or null with a notice.
// `want` asks for one surface; otherwise the one in front, else where the session opens.
async function sessionTab(session, want = null) {
  let tab = await targetTab().catch(() => null);
  let surface = surfaceOf(tab, session);
  if (!surface || (want && surface !== want)) {
    surface = want || homeSurface(session);
    tab = surface === "copy" ? await openCopy(session) : await openPage(session);
    if (!tab) {
      notify(surface === "copy" ? "This session has no saved copy." : "This session has no web page to go to.");
      return null;
    }
  }
  if (!(await pageReady(tab.id, session, surface === "copy" ? 40000 : 20000))) {
    notify(surface === "copy" ? "The saved copy has not finished loading. Try again in a moment." : "The page has not loaded its marks. Reload the page and try again.");
    return null;
  }
  return { tab, surface };
}

// If the tab in front shows this session's page, make it load its marks again. With
// `prefer`, marks made on that page go to this session even if the page has several.
async function refreshPage(session, { prefer = false } = {}) {
  if (!session) return;
  // Saved copies open in other tabs load theirs again too.
  chrome.runtime.sendMessage({ type: "marks:refresh", fresh: true, sessionId: session.id }).catch(() => {});
  const tab = await targetTab().catch(() => null);
  if (surfaceOf(tab, session) !== "page") return;
  if (prefer) {
    const { preferred = {} } = await chrome.storage.session.get("preferred");
    preferred[withoutHash(tab.url)] = session.id;
    await chrome.storage.session.set({ preferred });
  }
  await ensureMarker(tab.id);
  chrome.tabs.sendMessage(tab.id, { type: "marks:refresh", fresh: true }).catch(() => {});
}

async function openMarks(session) {
  marks = [];
  markStatus = { onPage: false, surface: null, ready: false, found: [], ink: null };
  setDrawButton(false);
  editing = null;
  clearAsk();
  renderMarks();
  await refreshPage(session, { prefer: true });
  loadMarks();
}

async function loadMarks() {
  const id = current?.id;
  if (!id) return;
  let list;
  try {
    list = await api(`/api/study/sessions/${id}/marks`);
  } catch (error) {
    notify(error.message);
    return;
  }
  if (current?.id !== id) return;
  marks = list;
  renderMarks();
  refreshMarkStatus();
}

// Which marks the page found, in page order (from every frame).
async function refreshMarkStatus() {
  const id = current?.id;
  if (!id) return;
  const tab = await targetTab().catch(() => null);
  const surface = surfaceOf(tab, current);
  let status = { onPage: false, surface: null, ready: false, found: [], ink: null };
  if (surface) {
    const mine = (await pageState(tab, current)).filter((state) => state.sessionId === id);
    const ink = mine.map((state) => state.ink).find((state) => state && state.sessionId === id) || null;
    status = { onPage: true, surface, ready: mine.length > 0, found: mine.flatMap((state) => state.found), ink };
  }
  if (current?.id !== id) return;
  markStatus = status;
  setDrawButton(Boolean(status.ink?.on));
  renderMarks();
}

function scheduleRender() {
  clearTimeout(renderTimer);
  renderTimer = setTimeout(renderMarks, 120);
}

function scheduleMarkStatus() {
  clearTimeout(statusTimer);
  statusTimer = setTimeout(refreshMarkStatus, 250);
}

function renderMarks() {
  clearTimeout(renderTimer);
  const textMarks = marks.filter((mark) => mark.kind !== "ink");
  const drawings = groupInk(marks.filter((mark) => mark.kind === "ink"));
  const counts = [];
  if (textMarks.length) counts.push(String(textMarks.length));
  if (drawings.length) counts.push(`${drawings.length} drawing${drawings.length === 1 ? "" : "s"}`);
  $("marks-count").textContent = counts.length ? `(${counts.join(" · ")})` : "";
  showUnsaved();
  $("marks-help").hidden = marks.length > 0;
  $("marks-elsewhere").hidden = !marks.length || markStatus.onPage;
  $("ink-label").hidden = !drawings.length;
  $("ink-list").replaceChildren(...drawings.map(drawingItem));
  // Keep a note being written, and the cursor in it, across redraws.
  const typing = document.activeElement?.classList.contains("mark-note-input") ? document.activeElement : null;
  const caret = typing ? [typing.selectionStart, typing.selectionEnd] : null;
  const place = new Map(markStatus.found.map((id, index) => [id, index]));
  const rank = (mark) => (place.has(mark.id) ? place.get(mark.id) : Infinity);
  const sorted = [...textMarks].sort((a, b) => rank(a) - rank(b) || a.id - b.id);
  if (textMarks.length && !$("map-hint").hidden) {
    $("map-hint").hidden = true; // marked at last: the button makes the map now
    $("map-box").hidden = !mapState;
  }
  $("marks-list").replaceChildren(...sorted.map(markItem));
  if (caret) {
    const input = $("marks-list").querySelector(".mark-note-input");
    if (input) {
      input.focus();
      input.setSelectionRange(...caret);
    }
  }
}

// Strokes the page could not save (ink.js keeps them, faded and dashed, and says so on the
// page too): say so here, with the Marks section open, and offer to try again.
let unsavedShown = 0;
function showUnsaved() {
  const ink = markStatus.ink;
  const failed = ink?.unsaved || 0;
  const where = markStatus.surface === "copy" ? "the saved copy" : "the page";
  $("ink-unsaved").hidden = !failed;
  if (failed) {
    const reason = ink.error ? ` ${ink.error}` : "";
    $("ink-unsaved-text").textContent = `${failed} stroke${failed === 1 ? "" : "s"} on ${where} not saved.${reason}`;
    const count = document.createElement("span");
    count.className = "unsaved-count";
    count.textContent = ` ${failed} not saved`;
    $("marks-count").append(count);
    if (failed > unsavedShown) $("marks").open = true;
  }
  unsavedShown = failed;
}

async function retryInk() {
  const session = current;
  if (!session) return;
  const tab = await targetTab().catch(() => null);
  const surface = surfaceOf(tab, session);
  if (surface === "copy") {
    await chrome.runtime.sendMessage({ type: "viewer:retry", sessionId: session.id }).catch(() => null);
  } else if (surface === "page") {
    await chrome.scripting.executeScript({
      target: { tabId: tab.id, frameIds: [0] },
      func: () => globalThis.__studyCompanionInk?.retry(),
    }).catch(() => []);
  }
  scheduleMarkStatus();
}
$("ink-retry").addEventListener("click", retryInk);

function button(label, onClick, className = "") {
  const element = Object.assign(document.createElement("button"), { type: "button", textContent: label, className });
  element.addEventListener("click", onClick);
  return element;
}

function markItem(mark) {
  const item = document.createElement("li");
  item.className = "mark";
  item.style.setProperty("--mark", `var(--mark-${MARK_COLORS.includes(mark.color) ? mark.color : "yellow"})`);
  const missing = markStatus.onPage && markStatus.ready && !markStatus.found.includes(mark.id);
  item.classList.toggle("missing", missing);

  const quote = button(mark.quote, () => revealMark(mark), "mark-quote");
  quote.title = missing ? `Not found on ${SURFACE_NAME[markStatus.surface]}` : "Show it on the page";
  item.append(quote);
  if (missing) {
    const status = document.createElement("p");
    status.className = "mark-status";
    status.textContent = markStatus.surface === "copy" ? "Not found on the saved copy" : "Not found on the page any more";
    item.append(status);
  }

  if (editing && editing.id === mark.id) {
    const box = document.createElement("div");
    box.className = "mark-edit";
    const input = document.createElement("textarea");
    input.className = "mark-note-input";
    input.rows = 3;
    input.maxLength = 4000;
    input.placeholder = "Your note";
    input.setAttribute("aria-label", "Note for this mark");
    input.value = editing.draft;
    input.addEventListener("input", () => { editing.draft = input.value; });
    const save = () => changeMark(mark, { note: input.value });
    const cancel = () => { editing = null; renderMarks(); };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) save();
      if (event.key === "Escape") cancel();
    });
    const row = document.createElement("div");
    row.className = "mark-edit-buttons";
    row.append(button("Save note", save, "primary"), button("Cancel", cancel));
    box.append(input, row);
    item.append(box);
  } else if (mark.note) {
    const note = document.createElement("p");
    note.className = "mark-note";
    note.textContent = mark.note;
    item.append(note);
  }

  const actions = document.createElement("div");
  actions.className = "mark-actions";
  const ask = button("Ask", () => askAbout(mark));
  ask.title = "Ask a question about this passage";
  const note = button(mark.note ? "Edit note" : "Add note", () => {
    editing = { id: mark.id, draft: mark.note };
    renderMarks();
    $("marks-list").querySelector(".mark-note-input")?.focus();
  });
  const swatches = MARK_COLORS.map((color) => {
    const swatch = button("", () => { if (color !== mark.color) changeMark(mark, { color }); }, "swatch");
    swatch.style.setProperty("--swatch", `var(--mark-${color})`);
    swatch.title = `Colour: ${color}`;
    swatch.setAttribute("aria-label", `Colour ${color}`);
    swatch.setAttribute("aria-pressed", String(color === mark.color));
    return swatch;
  });
  const spacer = document.createElement("span");
  spacer.className = "spacer";
  const remove = button("✕", () => deleteMark(mark), "mark-delete");
  remove.title = "Delete this mark";
  remove.setAttribute("aria-label", "Delete this mark");
  actions.append(ask, note, ...swatches, spacer, remove);
  item.append(actions);
  return item;
}

// Strokes drawn within a minute of each other, and near each other on the page (when the
// page is open to say where they are), make one drawing. Drawings are listed in page order.
function groupInk(list) {
  const strokes = new Map((markStatus.ink?.strokes || []).map((stroke) => [stroke.id, stroke]));
  const groups = [];
  for (const mark of [...list].sort((a, b) => a.id - b.id)) {
    const at = Date.parse(mark.created_at) || 0;
    const y = strokes.get(mark.id)?.y;
    const surface = mark.anchor?.surface === "copy" ? "copy" : "page";
    const last = groups[groups.length - 1];
    const close = y == null || last?.y == null || Math.abs(y - last.y) <= 300;
    if (last && last.surface === surface && at - last.until <= 60_000 && close) {
      last.marks.push(mark);
      last.until = at;
      if (y != null) last.y = y;
    } else {
      groups.push({ marks: [mark], until: at, y, surface });
    }
  }
  for (const group of groups) {
    const seen = group.marks.map((mark) => strokes.get(mark.id)).filter(Boolean);
    group.y = Math.min(...seen.map((stroke) => (stroke.y == null ? Infinity : stroke.y)), Infinity);
    group.hidden = seen.length > 0 && seen.every((stroke) => stroke.hidden);
    group.approx = seen.some((stroke) => stroke.approx);
    // Drawn on the other surface than the one in front, and shown on this one by its text.
    group.visiting = Boolean(markStatus.surface) && group.surface !== markStatus.surface;
    group.shownHere = group.visiting && seen.some((stroke) => !stroke.hidden);
  }
  const order = (group) => (group.surface === markStatus.surface ? 0 : 1); // the one in front first
  return groups.sort((a, b) => order(a) - order(b) || a.y - b.y || a.marks[0].id - b.marks[0].id);
}

function drawingItem(group) {
  const item = document.createElement("li");
  item.className = "mark drawing";
  const count = group.marks.length;
  const colors = [...new Set(group.marks.map((mark) => mark.color))];
  const title = button("", () => revealInk(group), "mark-quote");
  title.title = "Show it on the page";
  for (const color of colors) {
    const dot = document.createElement("span");
    dot.className = "ink-dot";
    dot.style.setProperty("--ink", `var(--ink-${["red", "blue", "green", "black"].includes(color) ? color : "red"})`);
    title.append(dot);
  }
  // Say where it was drawn; the other surface shows it only by its text.
  const where = isPdfSession(current) ? "" : group.surface === "copy" ? " on the saved copy" : " on the page";
  title.append(document.createTextNode(`Drawing${where} · ${count} stroke${count === 1 ? "" : "s"}`));
  item.append(title);
  const quote = group.marks.map((mark) => mark.quote).find(Boolean);
  if (quote) {
    const near = document.createElement("p");
    near.className = "near";
    near.textContent = `By “${quote}”`;
    item.append(near);
  }
  if (markStatus.surface === group.surface && (group.hidden || group.approx)) {
    const status = document.createElement("p");
    status.className = "mark-status";
    status.textContent = group.hidden
      ? "Hidden on the page now: the text it is by is not shown."
      : "The text it was drawn by has changed: shown where it was on the page.";
    item.append(status);
  } else if (group.visiting && !isPdfSession(current)) {
    const status = document.createElement("p");
    status.className = "mark-status where";
    status.textContent = group.shownHere
      ? "Shown here too, by its text."
      : `Only on ${SURFACE_NAME[group.surface]}.`;
    item.append(status);
  }
  const actions = document.createElement("div");
  actions.className = "mark-actions";
  const spacer = document.createElement("span");
  spacer.className = "spacer";
  const remove = button("✕", () => deleteDrawing(group), "mark-delete");
  remove.title = "Delete this drawing";
  remove.setAttribute("aria-label", "Delete this drawing");
  actions.append(button("Show", () => revealInk(group)), spacer, remove);
  item.append(actions);
  return item;
}

// Ask the page or the copy to show something; true if it could.
async function showThere(found, session, what) {
  if (found.surface === "copy") {
    const reply = await chrome.runtime.sendMessage({ type: "viewer:reveal", sessionId: session.id, ...what }).catch(() => null);
    return Boolean(reply?.ok);
  }
  if (what.inkIds) {
    const [frame] = await chrome.scripting.executeScript({
      target: { tabId: found.tab.id, frameIds: [0] },
      func: (list) => Boolean(globalThis.__studyCompanionInk?.reveal(list)),
      args: [what.inkIds],
    }).catch(() => []);
    return Boolean(frame?.result);
  }
  const frames = await inFrames(found.tab.id, (id) => Boolean(globalThis.__studyCompanionMarks?.reveal(id)), [what.markId]);
  return frames.some((frame) => frame.result);
}

async function revealInk(group) {
  const session = current;
  if (!session) return;
  // On the surface in front when it shows the drawing (by its text), else where it was drawn.
  const surface = group.shownHere ? markStatus.surface : group.surface;
  const found = await sessionTab(session, surface);
  if (!found || current?.id !== session.id) return;
  if (await showThere(found, session, { inkIds: group.marks.map((mark) => mark.id) })) $("notice").hidden = true;
  else notify(`This drawing is not shown on ${SURFACE_NAME[surface]} now.`);
}

async function deleteDrawing(group) {
  const count = group.marks.length;
  if (count > 1 && !confirm(`Delete this drawing (${count} strokes)?`)) return;
  const id = current?.id;
  const results = await Promise.allSettled(group.marks.map((mark) =>
    api(`/api/study/sessions/${id}/marks/${mark.id}`, { method: "DELETE" }).catch((error) => {
      if (error.status !== 404) throw error;
    })));
  const failed = results.find((result) => result.status === "rejected");
  if (failed) notify(failed.reason.message);
  if (current?.id !== id) return;
  const gone = new Set(group.marks.filter((_, i) => results[i].status === "fulfilled").map((mark) => mark.id));
  marks = marks.filter((mark) => !gone.has(mark.id));
  renderMarks();
  refreshPage(current);
}

function setDrawButton(on) {
  drawOn = on;
  $("draw").setAttribute("aria-pressed", String(on));
  $("draw").textContent = on ? "✎ Drawing…" : "✎ Draw";
}

// Draw mode on the session's page, going there first if needed.
async function toggleDraw() {
  const session = current;
  if (!session) return;
  $("draw").disabled = true;
  try {
    const found = await sessionTab(session);
    if (!found || current?.id !== session.id) return;
    const message = { type: "ink:mode", on: !drawOn, sessionId: session.id };
    const reply = await (found.surface === "copy"
      ? chrome.runtime.sendMessage(message)
      : chrome.tabs.sendMessage(found.tab.id, message, { frameId: 0 })).catch(() => null);
    if (!reply) notify("The page did not answer. Reload it and try again.");
    else if (!reply.ok) notify(reply.error);
    else {
      $("notice").hidden = true;
      setDrawButton(reply.on);
    }
  } finally {
    $("draw").disabled = false;
  }
}

// True if the passage was shown. `focus`: also bring its tab to the front (asked from the
// full-size map, a tab of its own). `elsewhere` (from the map): a passage that is not on
// the page or copy in front is looked for on the other one too.
async function revealMark(mark, { focus = false, elsewhere = false } = {}) {
  const session = current;
  if (!session) return false;
  const front = await targetTab().catch(() => null);
  const found = await sessionTab(session); // the page or copy in front, else go to the page
  if (!found || current?.id !== session.id) return false;
  if (surfaceOf(front, session) !== found.surface) await refreshMarkStatus();
  if (focus) {
    await chrome.tabs.update(found.tab.id, { active: true }).catch(() => {});
    await chrome.windows.update(found.tab.windowId, { focused: true }).catch(() => {});
  }
  if (await showThere(found, session, { markId: mark.id })) {
    $("notice").hidden = true;
    return true;
  }
  const other = found.surface === "copy" ? "page" : "copy";
  if (elsewhere && (other === "copy" ? session.copy : homeSurface(session) === "page" && canOpen(session.url))) {
    const there = await sessionTab(session, other);
    if (!there || current?.id !== session.id) return false;
    await refreshMarkStatus();
    if (await showThere(there, session, { markId: mark.id })) {
      $("notice").hidden = true;
      return true;
    }
    notify("This passage is on neither the page nor the saved copy. The mark stays here with its note.");
    return false;
  }
  if (found.surface === "copy") {
    notify("This passage is not on the saved copy. The mark stays here with its note.");
  } else {
    notify("This passage is not on the page any more. The mark stays here with its note.");
  }
  return false;
}

async function changeMark(mark, change) {
  const id = current?.id;
  let saved;
  try {
    saved = await api(`/api/study/sessions/${id}/marks/${mark.id}`, { method: "PATCH", body: change });
  } catch (error) {
    notify(error.message);
    return;
  }
  if (current?.id !== id) return;
  marks = marks.map((item) => (item.id === saved.id ? saved : item));
  if ("note" in change) editing = null;
  renderMarks();
  scheduleMap(); // the map shows notes and colours as they are now
  if ("color" in change) refreshPage(current);
}

async function deleteMark(mark) {
  if (mark.note && !confirm("Delete this mark and its note?")) return;
  const id = current?.id;
  try {
    await api(`/api/study/sessions/${id}/marks/${mark.id}`, { method: "DELETE" });
  } catch (error) {
    notify(error.message);
    if (error.status !== 404) return;
  }
  if (current?.id !== id) return;
  marks = marks.filter((item) => item.id !== mark.id);
  if (editing?.id === mark.id) editing = null;
  renderMarks();
  scheduleMap();
  refreshPage(current);
}

// "Ask" on a mark: the next question is about that passage, as with a selection.
function askAbout(mark) {
  askQuote = mark.quote;
  const short = mark.quote.length > 140 ? `${mark.quote.slice(0, 140)}…` : mark.quote;
  $("ask-about-text").textContent = `About your mark: “${short}”`;
  $("ask-about").hidden = false;
  $("question").focus();
}

function clearAsk() {
  askQuote = "";
  $("ask-about").hidden = true;
}

$("ask-about-clear").addEventListener("click", clearAsk);
$("draw").addEventListener("click", toggleDraw);
$("open-copy").addEventListener("click", async () => {
  if (current) await openCopy(current).catch((error) => notify(error.message));
});
$("save-copy").addEventListener("click", () => { if (current) saveCopy(current); });
$("session-link").addEventListener("click", (event) => {
  event.preventDefault();
  if (current) openPage(current).catch((error) => notify(error.message));
});
$("marks").addEventListener("toggle", () => chrome.storage.local.set({ marksOpen: $("marks").open }));
chrome.storage.local.get("marksOpen").then((stored) => { $("marks").open = Boolean(stored.marksOpen); });

// From marks.js and ink.js (what they show changed, draw mode went on or off) and
// background.js (a mark or stroke was made or rubbed out on the page).
chrome.runtime.onMessage.addListener((message) => {
  if (!message || !current || views.session.hidden) return;
  if (message.type === "marks:changed" && message.sessionId === current.id) {
    scheduleMap(); // deleted marks leave the map, new ones are counted
    if (message.added) {
      if (!marks.some((mark) => mark.id === message.added.id)) marks.push(message.added);
      scheduleRender();
      scheduleMarkStatus();
    } else if (message.removed != null) {
      marks = marks.filter((mark) => mark.id !== message.removed);
      scheduleRender();
    } else {
      loadMarks();
    }
  } else if (message.type === "marks:painted" || message.type === "ink:state") {
    scheduleMarkStatus();
  }
});

// ---------- the mind map made from the marks ----------
// "Mind map" sends what the page or the copy knows (the order of the marks on it, and the
// headings above marks saved without one) and the mini PC makes the map, or brings it up
// to date: the headings the marks are under, and the marked passages, in reading order.
// The keywords are written in the background; the map is read again until they are in.
// It is not a message of the conversation. Older maps drawn by the model from the
// conversation stay messages, and "Draft a map from the conversation instead" asks for one.

let mapState = null; // the open session's map, as GET /map gives it; null when it has none
let mapTimer = null;
let mapShown = ""; // what the outline shows, to redraw only when it changed
let mapPressed = false; // a press on its way

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function setMapButton() {
  // The map read last, else the summary in the session (before the map is read).
  const map = mapState || current?.map || null;
  $("make-map").textContent = !map ? "Mind map" : map.new_marks > 0 ? `Update map (${map.new_marks} new)` : "Update map";
  $("make-map").disabled = !current || mapPressed || map?.status === "building";
  $("map-draft").disabled = !current || current.status === "working" || !current.messages.some((m) => m.role === "assistant");
}

function openMap() {
  clearTimeout(mapTimer);
  mapState = null;
  mapShown = "";
  for (const id of ["map-hint", "map-box", "map-status", "map-thumb", "map-buttons"]) $(id).hidden = true;
  $("map-count").textContent = "";
  $("map-outline").replaceChildren();
  $("map-thumb").replaceChildren();
  if (current?.map) loadMap(); // the session says whether it has one
}

async function loadMap() {
  const id = current?.id;
  if (!id) return;
  clearTimeout(mapTimer);
  let map = null;
  try {
    map = await api(`/api/study/sessions/${id}/map`);
  } catch (error) {
    if (error.status !== 404) {
      if (current?.id === id) mapTimer = setTimeout(loadMap, POLL_MS * 2); // the mini PC may be restarting
      return;
    }
  }
  if (current?.id === id) renderMap(map);
}

function scheduleMap() {
  if (!mapState) return;
  clearTimeout(mapTimer);
  mapTimer = setTimeout(loadMap, 300);
}

function renderMap(map) {
  mapState = map;
  clearTimeout(mapTimer);
  if (map?.status === "building") mapTimer = setTimeout(loadMap, POLL_MS);
  setMapButton();
  $("map-box").hidden = !map && $("map-hint").hidden;
  if (!map) return;
  $("map-hint").hidden = true;
  const tree = MindMap.fromMarks(map);
  const count = tree.branches.reduce((sum, branch) => sum + branch.children.length, 0);
  const lines = [];
  if (map.status === "building") lines.push("Writing keywords…");
  if (map.error) lines.push(map.error);
  if (!count) lines.push("None of its marks are left.");
  if (map.new_marks > 0) lines.push(`${plural(map.new_marks, "new mark")}: press Update map.`);
  $("map-status").textContent = lines.join(" ");
  $("map-status").hidden = !lines.length;
  $("map-status").classList.toggle("error", Boolean(map.error));
  const json = JSON.stringify([map.central, map.branches]);
  if (json === mapShown) return;
  mapShown = json;
  $("map-count").textContent = count ? `(${plural(count, "mark")})` : "";
  // A small picture, unless the map is too big to read in one.
  const small = count > 0 && count <= 40;
  $("map-thumb").replaceChildren(...(small ? [MindMap.render(tree)] : []));
  $("map-thumb").hidden = !small;
  $("map-buttons").hidden = !count;
  const outline = MindMap.outline(tree, {
    keep: $("map-outline").firstElementChild,
    onMark: (child) => revealMark(marks.find((mark) => mark.id === child.markId) || { id: child.markId }, { elsewhere: true }),
  });
  $("map-outline").replaceChildren(outline);
}

function showMapHint() {
  $("map-hint").hidden = false;
  $("map-box").hidden = false;
  $("map-box").open = true;
  setMapButton();
  $("map-box").scrollIntoView({ block: "nearest" });
}

// What the page or the copy in front knows of this session's marks: their order there,
// and the headings above the marks saved without one. Nothing when neither is in front.
async function pageFacts(session) {
  const tab = await targetTab().catch(() => null);
  const surface = surfaceOf(tab, session);
  if (!surface) return {};
  let states;
  const headings = {};
  if (surface === "copy") {
    states = await pageState(tab, session);
    const found = await chrome.runtime.sendMessage({ type: "viewer:headings", sessionId: session.id }).catch(() => null);
    Object.assign(headings, found || {});
  } else {
    const frames = await inFrames(tab.id, () => {
      const marks = globalThis.__studyCompanionMarks;
      if (!marks || !marks.alive()) return null;
      return { ...marks.state(), headings: marks.headings ? marks.headings() : {} };
    });
    states = frames.map((frame) => frame.result).filter((state) => state && state.sessionId === session.id);
    for (const state of states) for (const [id, heading] of Object.entries(state.headings || {})) headings[id] ??= heading;
  }
  const order = [...new Set(states.filter((state) => state.sessionId === session.id).flatMap((state) => state.found))];
  return { order, headings };
}

async function buildMap() {
  const session = current;
  if (!session || mapPressed) return;
  if (!marks.some((mark) => mark.kind === "text" && mark.quote.trim())) return showMapHint();
  mapPressed = true;
  setMapButton();
  try {
    const facts = (await within(pageFacts(session), 6000, {})) || {};
    const headings = Object.fromEntries(Object.entries(facts.headings || {}).slice(0, 3000));
    const body = { page_order: (facts.order || []).slice(0, 3000), headings };
    const map = await api(`/api/study/sessions/${session.id}/map`, { method: "POST", body });
    if (current?.id !== session.id) return;
    $("notice").hidden = true;
    $("map-box").open = true;
    renderMap(map);
    $("map-box").scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (current?.id !== session.id) return;
    if (error.status === 422) {
      showMapHint();
    } else {
      notify(error.message);
      if (error.status === 409) loadMap(); // keywords still being written, perhaps from another computer
    }
  } finally {
    mapPressed = false;
    if (current?.id === session.id) setMapButton();
  }
}

async function openFullMap() {
  if (!current) return;
  const url = chrome.runtime.getURL(`mindmap.html#${current.id}/marks`);
  const open = (await chrome.tabs.query({ currentWindow: true })).find((tab) => tab.url === url);
  if (open) await chrome.tabs.update(open.id, { active: true });
  else await chrome.tabs.create({ url });
}

// "Show the passage" in the full-size map: go to it, if this session is open here.
chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  if (!message || message.type !== "mindmap:reveal" || !current || message.sessionId !== current.id) return false;
  const id = Number(message.markId);
  revealMark(marks.find((mark) => mark.id === id) || { id }, { focus: true, elsewhere: true }).then(
    (ok) => reply({ ok }),
    () => reply({ ok: false }),
  );
  return true; // answering later
});

// ---------- settings ----------

const MODEL_NAMES = { "claude-fable-5-2": "Fable 5.2", "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5" };
const EFFORT_NAMES = { low: "low", medium: "medium", high: "high", xhigh: "extra high", max: "max" };
const MODEL_PRICES = { "claude-fable-5-2": "$8 / $40", "claude-opus-5-5": "$4 / $20", "claude-sonnet-5-5": "$2 / $10" };
let studyBackend = "api";
const priceLine = (model) =>
  studyBackend === "subscription"
    ? " Runs on your Claude plan: nothing is billed per request, it counts against your plan's usage limits."
    : MODEL_PRICES[model] ? ` Price: ${MODEL_PRICES[model]} per million tokens in / out; thinking counts as out.` : "";

function showSettings() {
  show("settings");
  autoCopy().then((on) => { $("auto-copy").checked = on; });
  $("server").value = config.server || DEFAULT_SERVER;
  $("token").value = config.token;
  $("settings-result").textContent = "";
  if (config.server) loadModelChoice();
}

// The model and effort live on the mini PC, so every computer studies the same way.
async function loadModelChoice() {
  let s;
  try {
    s = await api("/api/study/settings");
  } catch {
    $("model-form").hidden = true;
    return;
  }
  const fill = (select, items, value) => {
    select.replaceChildren(...items.map((i) => Object.assign(document.createElement("option"), { value: i.id, textContent: i.description })));
    select.value = value;
  };
  studyBackend = s.backend || "api";
  fill($("model"), s.models, s.model);
  fill($("effort"), s.efforts, s.effort);
  $("model-help").textContent = "Applies from the next answer. More capable models and higher effort give deeper answers, but take longer and cost more." + priceLine(s.model);
  $("model-form").hidden = false;
}

async function saveModelChoice() {
  try {
    await api("/api/study/settings", { method: "PUT", body: { model: $("model").value, effort: $("effort").value } });
    $("model-help").textContent = `Saved: ${MODEL_NAMES[$("model").value]}, ${EFFORT_NAMES[$("effort").value]} effort. Applies from the next answer.` + priceLine($("model").value);
  } catch (error) {
    $("model-help").textContent = error.message;
  }
}
$("model").addEventListener("change", saveModelChoice);
$("auto-copy").addEventListener("change", () => chrome.storage.local.set({ autoCopy: $("auto-copy").checked }));
$("effort").addEventListener("change", saveModelChoice);

$("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  config = { server: $("server").value.trim(), token: $("token").value.trim() };
  await chrome.storage.local.set({ config });
  try {
    const health = await api("/api/health");
    $("settings-result").textContent =
      `Connected. Spent today: $${health.spent_today_usd.toFixed(2)} of $${health.daily_budget_usd.toFixed(2)}.`;
    loadModelChoice();
  } catch (error) {
    $("settings-result").textContent = error.message;
  }
});

// ---------- wiring ----------

$("back").addEventListener("click", showHome);
$("open-settings").addEventListener("click", showSettings);
$("study-page").addEventListener("click", () => study(false));
$("study-selection").addEventListener("click", () => study(true));
$("deeper").addEventListener("click", () => sendTurn("deeper"));
$("add-screen").addEventListener("click", addScreen);
$("make-map").addEventListener("click", buildMap);
$("map-draft").addEventListener("click", () => sendTurn("mindmap"));
$("map-thumb").addEventListener("click", openFullMap);
$("map-open").addEventListener("click", openFullMap);

// Courses often show one screen at a time at the same address: add the screen in front
// of you to this session, so summaries and questions cover everything read so far.
async function addScreen() {
  if (!current) return;
  let page;
  try {
    page = await capture();
  } catch (error) {
    notify(error.message);
    return;
  }
  if (!page.text.trim()) {
    notify("This screen has no readable text.");
    return;
  }
  const heading = page.text.trim().split("\n").find((line) => line.trim().length > 3) || page.title;
  try {
    const session = await api(`/api/study/sessions/${current.id}/turns`, {
      method: "POST",
      body: { kind: "add", text: page.text, quote: heading.trim().slice(0, 200) },
    });
    $("notice").hidden = true;
    renderSession(session);
  } catch (error) {
    notify(error.message);
    if (error.status === 409) refreshSession(current.id);
  }
}
$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("question").value.trim();
  if (text && (await sendTurn("question", text))) $("question").value = "";
});
$("question").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});

// Keep the "This page" card in step with the tab in front.
chrome.tabs.onActivated.addListener(() => {
  if (!views.home.hidden) showHome();
  else if (!views.session.hidden) scheduleMarkStatus();
});
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  if (tab.active && (change.title || change.url) && !views.home.hidden) refreshPageCard();
  if (tab.active && (change.status === "complete" || change.url) && !views.session.hidden) scheduleMarkStatus();
});
// Coming back to the panel: another computer may have moved the session on.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && current) refreshSession(current.id);
});

(async function start() {
  warnIfNotReloaded().then(repairWorker);
  const stored = await chrome.storage.local.get("config");
  if (stored.config?.server) {
    config = stored.config;
    showHome();
  } else {
    showSettings();
  }
})();
