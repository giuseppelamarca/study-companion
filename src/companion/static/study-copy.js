// The saved copy on the iPad (/study/copy.html?session=<id>): the extension's own viewer
// (copy.js, with marks.js and ink.js, through study-shim.js), plus what a touch screen
// needs and a browser tab without the side panel:
//   - a finger scrolls instead of drawing once the Apple Pencil has been used, and a palm
//     resting on the screen while the Pencil is down does nothing;
//   - iOS sends no mouseup after selecting text, so the Mark button is asked for when the
//     selection settles;
//   - "Ask" about the selected passage, and a note for a passage just marked;
//   - #mark=<id> or #ink=<id>,<id> in the address shows that mark or drawing;
//   - Safari ignores beforeunload, so leaving through this page's own links asks first
//     while strokes are not saved.

const $ = (id) => document.getElementById(id);
const sessionId = new URLSearchParams(location.search).get("session") || "";
const valid = /^[0-9a-f]{32}$/.test(sessionId);
const sessionPage = valid ? `/study?session=${sessionId}` : "/study";
const PEN_KEY = "studyCompanion.penSeen";

const inkApi = () => {
  const api = globalThis.__studyCompanionInk;
  return api && api.alive() ? api : null;
};
const marksApi = () => {
  const api = globalThis.__studyCompanionMarks;
  return api && api.alive() ? api : null;
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

$("back").href = sessionPage;

if (typeof CSS === "undefined" || !("highlights" in CSS)) {
  $("study-note").textContent = "This iPad cannot show highlights: they need iPadOS 17.2 or later. Your marks are still saved.";
  $("study-note").hidden = false;
}

// ---------- the mini PC ----------

async function api(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: { "X-Companion": "1", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
  } catch {
    throw new Error("Cannot reach the mini PC.");
  }
  if (response.status === 401) {
    location.href = "/login";
    throw new Error("Sign in first.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(typeof data.detail === "string" ? data.detail : `The server answered ${response.status}.`), { status: response.status });
  return data;
}

// ---------- leaving with strokes not saved ----------

function mayLeave() {
  const ink = inkApi();
  if (!ink) return true;
  const { unsaved, saving } = ink.state();
  const count = unsaved + saving;
  if (!count) return true;
  return confirm(`${count} stroke${count === 1 ? " is" : "s are"} not saved yet. Leave anyway?`);
}

$("back").addEventListener("click", (event) => {
  if (!mayLeave()) event.preventDefault();
});

// ---------- the pen, a finger, a palm ----------
// ink.js draws with whatever touches its layer. Once a pen has been seen on this device, a
// finger on the layer scrolls the page instead (and never reaches ink.js), and nothing
// scrolls while a pen is down: that touch is the hand resting on the screen. Before any pen
// is seen, a finger draws, as in the extension.

let penSeen = false;
try {
  penSeen = localStorage.getItem(PEN_KEY) === "yes";
} catch {}
const pensDown = new Set();
let pan = null; // { pointerId, x, y } for the finger that scrolls

const onInkLayer = (event) => event.target && event.target.localName === "study-companion-ink";
const drawing = () => Boolean(inkApi()?.state().on);

function penDown(event) {
  pensDown.add(event.pointerId);
  pan = null;
  if (!penSeen) {
    penSeen = true;
    try {
      localStorage.setItem(PEN_KEY, "yes");
    } catch {}
  }
}

const capture = { capture: true, passive: false };
addEventListener("pointerdown", (event) => {
  if (event.pointerType === "pen") return penDown(event);
  if (event.pointerType !== "touch" || !penSeen || !onInkLayer(event) || !drawing()) return;
  event.stopImmediatePropagation(); // ink.js never sees it
  if (!pan && !pensDown.size) pan = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
}, capture);
addEventListener("pointermove", (event) => {
  if (event.pointerType !== "touch" || !penSeen || !onInkLayer(event)) return;
  if (!drawing() && !pan) return;
  event.stopImmediatePropagation();
  if (!pan || pan.pointerId !== event.pointerId || pensDown.size) return;
  const dx = event.clientX - pan.x;
  const dy = event.clientY - pan.y;
  pan.x = event.clientX;
  pan.y = event.clientY;
  scrollBy(-dx, -dy);
}, capture);
for (const type of ["pointerup", "pointercancel"]) {
  addEventListener(type, (event) => {
    if (event.pointerType === "pen") {
      pensDown.delete(event.pointerId);
      return;
    }
    if (event.pointerType !== "touch") return;
    const mine = pan && pan.pointerId === event.pointerId;
    if (mine) pan = null;
    if (mine || (penSeen && onInkLayer(event) && drawing())) event.stopImmediatePropagation();
  }, capture);
}

// ---------- selecting text ----------
// The last passage selected on the pages, for "Ask" (tapping the button may clear it).

let lastQuote = "";
let quoteTimer = null;
let settleTimer = null;
let markerTouch = 0; // when a finger or pen went down on the Mark button

function selectedOnPages() {
  const selection = getSelection();
  if (!selection || selection.isCollapsed || !selection.rangeCount) return "";
  const range = selection.getRangeAt(0);
  if (!$("pages").contains(range.commonAncestorContainer)) return "";
  return selection.toString().trim();
}

// Tapping the Mark button can clear the selection on iOS before the tap arrives, and
// marks.js hides its button when the selection goes: keep it while the tap is under way.
addEventListener("pointerdown", (event) => {
  if (event.target && event.target.localName === "study-companion-marker") markerTouch = Date.now();
}, { capture: true });
addEventListener("selectionchange", (event) => {
  if (Date.now() - markerTouch < 800) event.stopImmediatePropagation();
}, { capture: true });

document.addEventListener("selectionchange", () => {
  const text = selectedOnPages();
  clearTimeout(quoteTimer);
  if (text) lastQuote = text;
  else quoteTimer = setTimeout(() => { lastQuote = ""; }, 1500);
  // iOS: no mouseup after a touch or Pencil selection, which is when marks.js offers its
  // Mark button. Say the selection is done once it has settled.
  clearTimeout(settleTimer);
  if (!text || drawing()) return;
  settleTimer = setTimeout(() => {
    if (selectedOnPages() && !drawing()) document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  }, 400);
});

// ---------- asking about a passage ----------

function openAsk() {
  const quote = (selectedOnPages() || lastQuote).slice(0, 8000);
  $("ask-box").dataset.quote = quote;
  $("ask-quote").textContent = quote ? `About: “${quote.length > 300 ? `${quote.slice(0, 300)}…` : quote}”` : "Select a passage first to ask about it, or ask about the whole text.";
  $("ask-quote").classList.toggle("hint", !quote);
  $("ask-error").hidden = true;
  $("ask-box").hidden = false;
  $("ask-open").setAttribute("aria-expanded", "true");
  $("ask-text").focus();
}

function closeAsk() {
  $("ask-box").hidden = true;
  $("ask-open").setAttribute("aria-expanded", "false");
}

$("ask-open").addEventListener("click", () => ($("ask-box").hidden ? openAsk() : closeAsk()));
$("ask-cancel").addEventListener("click", closeAsk);
$("ask-box").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("ask-text").value.trim();
  if (!text) return $("ask-text").focus();
  if (!valid) return;
  $("ask-send").disabled = true;
  $("ask-error").hidden = true;
  try {
    await api(`/api/study/sessions/${sessionId}/turns`, {
      method: "POST",
      body: { kind: "question", text, quote: $("ask-box").dataset.quote || "" },
    });
  } catch (error) {
    $("ask-error").textContent = error.message;
    $("ask-error").hidden = false;
    $("ask-send").disabled = false;
    return;
  }
  $("ask-text").value = "";
  $("ask-send").disabled = false;
  closeAsk();
  if (mayLeave()) location.href = sessionPage; // the answer is written there
});

// ---------- a note for the passage just marked ----------

let markedId = null;
let markedTimer = null;

function showMarked(mark) {
  markedId = mark.id;
  $("marked-text").textContent = "Marked.";
  $("marked-form").hidden = true;
  $("marked-note").hidden = false;
  $("marked").classList.remove("typing");
  $("marked-input").value = "";
  $("marked").hidden = false;
  clearTimeout(markedTimer);
  markedTimer = setTimeout(hideMarked, 8000);
}

function hideMarked() {
  clearTimeout(markedTimer);
  $("marked").hidden = true;
  $("marked").classList.remove("typing");
  markedId = null;
}

$("marked-close").addEventListener("click", hideMarked);
$("marked-note").addEventListener("click", () => {
  clearTimeout(markedTimer);
  $("marked-note").hidden = true;
  $("marked-form").hidden = false;
  $("marked").classList.add("typing"); // at the top, where the keyboard does not reach
  $("marked-input").focus();
});
$("marked-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (markedId == null) return;
  $("marked-save").disabled = true;
  try {
    await api(`/api/study/sessions/${sessionId}/marks/${markedId}`, { method: "PATCH", body: { note: $("marked-input").value } });
    hideMarked();
    chrome.runtime.sendMessage({ type: "marks:refresh", fresh: true }); // marks.js shows the note tag
  } catch (error) {
    $("marked-text").textContent = `Not saved: ${error.message}`;
  } finally {
    $("marked-save").disabled = false;
  }
});

// background.js (here, through the shim) says when a mark was saved.
chrome.runtime.onMessage.addListener((message) => {
  if (message && message.type === "marks:changed" && message.sessionId === sessionId && message.added?.kind === "text") {
    showMarked(message.added);
  }
  return false;
});

// ---------- #mark= and #ink= ----------

async function revealFromAddress() {
  const hash = location.hash.slice(1);
  const mark = /^mark=(\d+)$/.exec(hash);
  const ink = /^ink=(\d+(?:,\d+)*)$/.exec(hash);
  if (!mark && !ink) return;
  const until = Date.now() + 8000;
  if (mark) {
    const id = Number(mark[1]);
    while (Date.now() < until) {
      if (marksApi()?.state().found.includes(id)) return void marksApi().reveal(id);
      await sleep(200);
    }
    showNote("This passage is not on the saved copy. The mark is still kept.");
  } else {
    const ids = ink[1].split(",").map(Number);
    while (Date.now() < until) {
      const shown = inkApi()?.state().strokes.some((stroke) => ids.includes(stroke.id));
      if (shown && inkApi().reveal(ids)) return;
      await sleep(200);
    }
    showNote("This drawing is not shown on the saved copy.");
  }
}

function showNote(text) {
  $("study-note").textContent = text;
  $("study-note").hidden = false;
  setTimeout(() => { $("study-note").hidden = true; }, 6000);
}

function ready() {
  return new Promise((resolve) => {
    if (document.documentElement.dataset.ready === "true") return resolve();
    const watcher = new MutationObserver(() => {
      if (document.documentElement.dataset.ready !== "true") return;
      watcher.disconnect();
      resolve();
    });
    watcher.observe(document.documentElement, { attributes: true, attributeFilter: ["data-ready"] });
  });
}

// A PDF sent from this device has "upload:<name>" for its address: say so plainly.
function plainMeta() {
  const meta = $("meta");
  meta.textContent = meta.textContent.replace(/(^| · )upload:/, "$1from this device: ");
}

// Split View, Slide Over and Stage Manager change the window's width with no turn of the
// iPad. copy.js fits the pages to the width again when the screen turns, so say it turned.
let lastWidth = document.documentElement.clientWidth;
let widthTimer = null;
addEventListener("resize", () => {
  const width = document.documentElement.clientWidth;
  if (Math.abs(width - lastWidth) < 2) return; // the toolbars or the keyboard: height only
  lastWidth = width;
  clearTimeout(widthTimer);
  widthTimer = setTimeout(() => screen.orientation?.dispatchEvent(new Event("change")), 250);
});

ready().then(() => {
  plainMeta();
  revealFromAddress();
});
addEventListener("hashchange", revealFromAddress);
