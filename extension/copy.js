// The saved copy of a studied page (copy.html?session=<id>): a PDF printed from your own
// tab when the session was made, or the PDF you studied. PDF.js (vendor/pdfjs, no network
// at run time) draws the pages and lays their text over them, transparent, so it can be
// selected; then marks.js and ink.js run here as they do on the live page. Text marks are
// shared with the live page (found wherever their text is); ink drawn here belongs to the
// copy. It is tied to the sheet it is on, which only changes size with the zoom, so it
// stays exactly in place, and to the text next to it, so the live page shows it too; ink
// drawn on the live page shows here by its text (see ink.js).
import * as pdfjs from "./vendor/pdfjs/pdf.min.mjs";

pdfjs.GlobalWorkerOptions.workerSrc = chrome.runtime.getURL("vendor/pdfjs/pdf.worker.min.mjs");

const $ = (id) => document.getElementById(id);
const sessionId = new URLSearchParams(location.search).get("session") || "";
const ZOOMS = [0.5, 0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
const MAX_WIDTH = 980; // the widest a page is drawn at 100%
let zoom = 1;
let fit = 1; // the scale at which a page is as wide as the window allows
let pdf = null;
let config = null;
let myTab = null;
const sheets = []; // { n, div, canvas, text, page, base, layer, shown, drawn, task }

async function api(path, { raw = false } = {}) {
  let response;
  try {
    response = await fetch(config.server.replace(/\/+$/, "") + path, {
      headers: { "X-Companion": "1", ...(config.token ? { Authorization: `Bearer ${config.token}` } : {}) },
      cache: "no-store",
    });
  } catch {
    throw new Error(`Cannot reach the mini PC at ${config.server}.`);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `The server answered ${response.status}.`);
  }
  return raw ? new Uint8Array(await response.arrayBuffer()) : response.json();
}

function status(text) {
  $("status").textContent = text;
  $("status").hidden = !text;
}

const scale = () => fit * zoom;

function size(sheet) {
  const s = scale();
  sheet.div.style.width = `${sheet.base.width * s}px`;
  sheet.div.style.height = `${sheet.base.height * s}px`;
  sheet.div.style.setProperty("--scale-factor", String(s));
}

// Draw a page into a fresh canvas, then swap it in (no blank flash on zoom).
async function draw(sheet) {
  const s = scale();
  if (sheet.drawn === s || sheet.task) return;
  const ratio = Math.min(2, devicePixelRatio || 1);
  const viewport = sheet.page.getViewport({ scale: s * ratio });
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  canvas.setAttribute("aria-hidden", "true");
  sheet.task = sheet.page.render({ canvasContext: canvas.getContext("2d"), viewport });
  try {
    await sheet.task.promise;
  } catch {
    sheet.task = null;
    return; // cancelled: scrolled away
  }
  sheet.task = null;
  sheet.canvas.replaceWith(canvas);
  sheet.canvas = canvas;
  sheet.drawn = s;
  if (sheet.shown && scale() !== s) draw(sheet);
}

// Pages far from view give their canvas back, so a long copy does not fill the memory.
function release(sheet) {
  if (sheet.task) sheet.task.cancel();
  sheet.task = null;
  if (sheet.drawn) {
    sheet.canvas.width = 0;
    sheet.canvas.height = 0;
    sheet.drawn = 0;
  }
}

async function layOut() {
  const box = $("pages");
  for (let n = 1; n <= pdf.numPages; n += 1) {
    const page = await pdf.getPage(n);
    const div = document.createElement("div");
    div.className = "page";
    div.id = `page-${n}`;
    div.dataset.inkSurface = String(n); // ink.js ties strokes to this sheet
    div.setAttribute("role", "region");
    div.setAttribute("aria-label", `Page ${n} of ${pdf.numPages}`);
    const canvas = document.createElement("canvas");
    const text = document.createElement("div");
    text.className = "textLayer";
    div.append(canvas, text);
    box.append(div);
    sheets.push({ n, div, canvas, text, page, base: page.getViewport({ scale: 1 }), layer: null, shown: false, drawn: 0, task: null });
  }
  fitWidth();
  sheets.forEach(size);
  // The text of every page now: marks are searched for in all of it.
  for (const sheet of sheets) {
    sheet.layer = new pdfjs.TextLayer({
      textContentSource: await sheet.page.getTextContent(),
      container: sheet.text,
      viewport: sheet.page.getViewport({ scale: scale() }),
    });
    await sheet.layer.render();
  }
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const sheet = sheets.find((item) => item.div === entry.target);
      sheet.shown = entry.isIntersecting;
      if (sheet.shown) draw(sheet);
      else release(sheet);
    }
  }, { rootMargin: "1200px 0px" });
  for (const sheet of sheets) watcher.observe(sheet.div);
}

function setZoom(next) {
  const root = document.scrollingElement;
  const at = root.scrollHeight ? (scrollY + innerHeight / 2) / root.scrollHeight : 0;
  zoom = next;
  $("zoom").textContent = `${Math.round(zoom * 100)}%`;
  for (const sheet of sheets) {
    size(sheet);
    if (sheet.layer) sheet.layer.update({ viewport: sheet.page.getViewport({ scale: scale() }) });
    if (sheet.shown) draw(sheet);
  }
  scrollTo(scrollX, at * root.scrollHeight - innerHeight / 2);
}

// The scale at which the widest page fills the window.
function fitWidth() {
  const widest = Math.max(...sheets.map((sheet) => sheet.base.width));
  fit = Math.max(0.3, Math.min(MAX_WIDTH, document.documentElement.clientWidth - 32) / widest);
}

// A tablet turned from landscape to portrait would otherwise scroll sideways. The window
// may only take its new width a moment later, so fit again when it does.
function refit() {
  if (!sheets.length) return;
  fitWidth();
  setZoom(zoom);
}
screen.orientation?.addEventListener("change", () => {
  refit();
  addEventListener("resize", refit, { once: true });
});

function step(direction) {
  const i = ZOOMS.findIndex((value) => value >= zoom - 1e-6);
  const next = ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, (i < 0 ? ZOOMS.length - 1 : i) + direction))];
  if (next !== zoom) setZoom(next);
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.onload = resolve;
    script.onerror = () => reject(new Error(`${src} did not load`));
    document.head.append(script);
  });
}

// What the side panel asks this copy (it cannot run scripts in extension pages).
function viewerState() {
  const marks = globalThis.__studyCompanionMarks;
  const ink = globalThis.__studyCompanionInk;
  const state = marks && marks.alive() ? marks.state() : null;
  if (!state) return null;
  return { ...state, ink: ink && ink.alive() ? ink.state() : null, pages: sheets.length, selection: String(getSelection() || "").trim() };
}

chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  if (!message) return false;
  if (message.type === "viewer:draw") {
    // The keyboard shortcut, from background.js, for the tab it was pressed in.
    const ink = globalThis.__studyCompanionInk;
    if (message.tabId === myTab && ink && ink.alive()) ink.setMode(!ink.state().on);
    return false;
  }
  if (message.sessionId !== sessionId) return false;
  if (message.type === "viewer:state") {
    reply(viewerState());
  } else if (message.type === "viewer:reveal") {
    const marks = globalThis.__studyCompanionMarks;
    const ink = globalThis.__studyCompanionInk;
    let ok = false;
    if (message.markId != null && marks) ok = marks.reveal(message.markId);
    if (Array.isArray(message.inkIds) && ink) ok = ink.reveal(message.inkIds);
    reply({ ok: Boolean(ok) });
  } else if (message.type === "viewer:retry") {
    const ink = globalThis.__studyCompanionInk;
    reply({ ok: true, count: ink && ink.alive() ? ink.retry() : 0 });
  }
  return false;
});

$("zoom-in").addEventListener("click", () => step(1));
$("zoom-out").addEventListener("click", () => step(-1));

(async function start() {
  chrome.tabs.getCurrent().then((tab) => { myTab = tab ? tab.id : null; }).catch(() => {});
  if (!/^[0-9a-f]{32}$/.test(sessionId)) return status("This link does not name a study session.");
  ({ config } = await chrome.storage.local.get("config"));
  if (!config || !config.server) return status("Open the Study Companion panel and set the mini PC address first.");
  let session;
  try {
    session = await api(`/api/study/sessions/${sessionId}`);
  } catch (error) {
    return status(error.message);
  }
  const isPdf = session.copy && session.copy.kind === "pdf";
  document.title = `${session.title} · ${isPdf ? "PDF" : "saved copy"}`;
  $("title").textContent = session.title;
  const when = session.copy ? new Date(session.copy.saved_at).toLocaleString() : "";
  $("meta").textContent = session.copy
    ? `${isPdf ? "PDF kept" : "Copy of the page saved"} ${when} · ${session.url}`
    : session.url;
  if (/^(https?|file):/i.test(session.url)) {
    $("live").href = session.url;
    $("live").textContent = isPdf ? "Open the original" : "Open the live page";
    $("live").hidden = false;
  }
  if (!session.copy) {
    return status("This session has no saved copy yet. Open its page and press “Save a copy” in the side panel.");
  }
  let data;
  try {
    data = await api(`/api/study/sessions/${sessionId}/copy`, { raw: true });
    pdf = await pdfjs.getDocument({
      data,
      isEvalSupported: false,
      cMapUrl: chrome.runtime.getURL("vendor/pdfjs/cmaps/"),
      cMapPacked: true,
      standardFontDataUrl: chrome.runtime.getURL("vendor/pdfjs/standard_fonts/"),
    }).promise;
  } catch (error) {
    return status(`The saved copy could not be opened: ${error.message}`);
  }
  status(`Laying out ${pdf.numPages} page${pdf.numPages === 1 ? "" : "s"}…`);
  await layOut();
  status("");
  // Marks and ink, as on the live page; ink drawn here is kept as the copy's.
  globalThis.__studyCompanionSurface = "copy";
  try {
    await loadScript("marks.js");
    await loadScript("ink.js");
  } catch (error) {
    status(error.message);
  }
  document.documentElement.dataset.ready = "true"; // for the browser check
})();
