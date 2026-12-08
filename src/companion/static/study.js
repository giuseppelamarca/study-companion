// The study sessions, for a browser without the extension (Safari on the iPad): the list,
// one session's conversation with "More detail", the mind map and questions, its marks and
// drawings, and studying a PDF from this device. The saved copy opens in /study/copy.html,
// the extension's own viewer. Everything comes from the mini PC this page is served by.
//
// /study                 the list
// /study?session=<id>    one session

const $ = (id) => document.getElementById(id);
const POLL_MS = 1500;
const MAX_COPY_BYTES = 60_000_000;
const KIND_LABEL = { overview: "Overview", deeper: "More detail", question: "Answer", add: "New part", mindmap: "Mind map" };
const MARK_COLORS = ["yellow", "green", "blue", "pink"];
const INK_COLORS = ["red", "blue", "green", "black"];
const NOTICE_KEY = "studyCompanion.notice"; // a message for the next page, in sessionStorage

const sessionId = new URLSearchParams(location.search).get("session") || "";
let current = null; // the session shown
let pollTimer = null;
let marks = [];
let editing = null; // { id, draft } while a note is being written
let askQuote = ""; // the marked passage the next question is about

// ---------- the mini PC ----------

// Same origin, signed in by the cookie. `pdf`: a Blob or File sent as is.
async function api(path, { method = "GET", body, pdf } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: {
        "X-Companion": "1",
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(pdf ? { "Content-Type": "application/pdf" } : {}),
      },
      body: pdf || (body ? JSON.stringify(body) : undefined),
      cache: "no-store",
    });
  } catch {
    throw new Error("Cannot reach the mini PC.");
  }
  if (response.status === 401) {
    location.href = "/login";
    throw new Error("Sign in first.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : `The server answered ${response.status}.`;
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

function notify(text) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}

function remember(text) {
  try {
    sessionStorage.setItem(NOTICE_KEY, text);
  } catch {}
}

function recall() {
  try {
    const text = sessionStorage.getItem(NOTICE_KEY);
    sessionStorage.removeItem(NOTICE_KEY);
    return text || "";
  } catch {
    return "";
  }
}

function timeAgo(iso) {
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return new Date(iso).toLocaleDateString();
}

function el(tag, props = {}, ...children) {
  const element = Object.assign(document.createElement(tag), props);
  element.append(...children);
  return element;
}

function button(label, onClick, className = "") {
  const element = el("button", { type: "button", textContent: label, className });
  element.addEventListener("click", onClick);
  return element;
}

const isPdf = (session) => session?.copy?.kind === "pdf";
const copyLink = (id, hash = "") => `/study/copy.html?session=${id}${hash}`;
const uploaded = (session) => String(session.url || "").startsWith("upload:");

// ---------- the list ----------

async function showList() {
  $("view-list").hidden = false;
  $("sessions").setAttribute("aria-busy", "true");
  let sessions;
  try {
    sessions = await api("/api/study/sessions");
  } catch (error) {
    notify(error.message);
    return;
  }
  $("sessions").replaceChildren(...sessions.map((session) => {
    const state = session.status === "working" ? "writing… · " : session.status === "error" ? "stopped · " : "";
    const copy = isPdf(session) ? "PDF" : session.copy ? "saved copy" : "no saved copy";
    const link = el("a", { className: "session", href: `/study?session=${session.id}` },
      el("strong", { textContent: session.title || "Untitled" }),
      el("span", { className: "meta", textContent: `${state}${timeAgo(session.updated_at)} · ${copy}` }));
    link.classList.toggle("no-copy", !session.copy);
    return el("li", {}, link);
  }));
  $("no-sessions").hidden = sessions.length > 0;
  $("sessions").setAttribute("aria-busy", "false");
}

// ---------- one session ----------

function renderMindMap(message) {
  const box = el("div");
  let data;
  try {
    data = JSON.parse(message.content);
  } catch {
    box.textContent = "This mind map could not be read.";
    return box;
  }
  const details = el("details", { open: true, className: "mindmap" }, el("summary", { textContent: data.central || "Mind map" }));
  details.append(MindMap.outline(data));
  box.append(details);
  return box;
}

function renderSession(session) {
  const firstRender = !current || current.id !== session.id;
  const had = firstRender ? 0 : current.messages.length;
  current = session;
  document.title = `${session.title} · Study`;
  $("heading").textContent = session.title || "Untitled";
  $("session-url").textContent = uploaded(session) ? `PDF from this device: ${session.url.slice(7)}` : session.url;
  // The page the session was made from, in a new tab (an uploaded PDF has none).
  const web = /^https?:\/\//i.test(session.url || "");
  $("open-page").hidden = !web;
  if (web) $("open-page").href = session.url;
  else $("open-page").removeAttribute("href");
  renderCopyRow();

  const box = $("messages");
  if (firstRender) box.replaceChildren();
  let level = 0;
  let firstNew = null;
  session.messages.forEach((message, index) => {
    if (message.role === "assistant" && message.kind === "deeper") level += 1;
    if (index < had) return; // already on screen
    if (!message.content) return;
    const item = el("article", { className: `message ${message.role}` });
    if (message.role === "assistant") {
      item.append(el("p", { className: "kind", textContent: (KIND_LABEL[message.kind] || "Answer") + (message.kind === "deeper" ? ` · level ${level}` : "") }));
    } else if (message.kind === "deeper" || message.kind === "add" || message.kind === "mindmap") {
      item.classList.add("step");
    }
    const body = el("div", { className: "body" });
    if (message.role === "assistant" && message.kind === "mindmap") {
      body.append(renderMindMap(message));
    } else {
      body.innerHTML = renderMarkdown(message.content); // renderMarkdown escapes all HTML first
    }
    item.append(body);
    box.append(item);
    if (!firstNew) firstNew = item;
  });
  if (!firstRender && firstNew) firstNew.scrollIntoView({ block: "start", behavior: "smooth" });

  const working = session.status === "working";
  const answered = session.messages.some((m) => m.role === "assistant");
  $("working").hidden = !working;
  const last = session.messages[session.messages.length - 1];
  $("working-text").textContent = !session.messages.length
    ? "Reading the text…"
    : last && last.kind === "mindmap" ? "Building the mind map…" : "Writing…";
  $("session-error").hidden = session.status !== "error";
  $("session-error").textContent = session.error || "";
  $("deeper").disabled = working || !answered;
  const hasMap = session.messages.some((m) => m.role === "assistant" && m.kind === "mindmap");
  $("make-map").textContent = hasMap ? "Update map" : "Mind map";
  $("make-map").disabled = working || !answered;
  $("ask").disabled = working;

  clearTimeout(pollTimer);
  if (working) pollTimer = setTimeout(refreshSession, POLL_MS);
}

async function refreshSession() {
  if (!current) return;
  clearTimeout(pollTimer);
  try {
    renderSession(await api(`/api/study/sessions/${current.id}`));
  } catch (error) {
    notify(error.message);
    if (error.status !== 404) pollTimer = setTimeout(refreshSession, POLL_MS * 2); // the mini PC may be restarting
  }
}

function renderCopyRow() {
  const session = current;
  const copy = session.copy;
  const size = copy ? ` (${copy.bytes >= 1e6 ? `${(copy.bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(copy.bytes / 1000))} kB`})` : "";
  $("copy-info").textContent = isPdf(session)
    ? `The PDF is kept on the mini PC${size}.`
    : copy
      ? `Copy of the page saved ${new Date(copy.saved_at).toLocaleString()}${size}.`
      : uploaded(session)
        ? "The PDF was not kept. Add it again to read and mark it here."
        : "No saved copy yet. Save one on the PC: side panel, “Save a copy”.";
  $("open-copy").hidden = !copy;
  $("open-copy").href = copyLink(session.id);
  $("open-copy").textContent = isPdf(session) ? "Open the PDF" : "Open saved copy";
  $("add-pdf").hidden = Boolean(copy) || !uploaded(session);
}

async function sendTurn(kind, text = "") {
  if (!current) return false;
  const quote = kind === "question" ? askQuote.slice(0, 8000) : "";
  try {
    const session = await api(`/api/study/sessions/${current.id}/turns`, { method: "POST", body: { kind, text, quote } });
    notify("");
    renderSession(session);
    return true;
  } catch (error) {
    notify(error.message);
    if (error.status === 409) refreshSession(); // another computer got there first
    return false;
  }
}

async function openSession(id) {
  $("view-session").hidden = false;
  $("back-list").hidden = false;
  let session;
  try {
    session = await api(`/api/study/sessions/${id}`);
  } catch (error) {
    $("heading").textContent = "Study session";
    notify(error.status === 404 ? "This study session is not on the mini PC any more." : error.message);
    return;
  }
  renderSession(session);
  loadMarks();
}

// ---------- marks and drawings ----------

async function loadMarks() {
  if (!current) return;
  const id = current.id;
  try {
    const list = await api(`/api/study/sessions/${id}/marks`);
    if (current?.id !== id) return;
    marks = list;
  } catch (error) {
    notify(error.message);
    return;
  }
  renderMarks();
}

function renderMarks() {
  const textMarks = marks.filter((mark) => mark.kind !== "ink").sort((a, b) => a.id - b.id);
  const drawings = groupInk(marks.filter((mark) => mark.kind === "ink"));
  const counts = [];
  if (textMarks.length) counts.push(String(textMarks.length));
  if (drawings.length) counts.push(`${drawings.length} drawing${drawings.length === 1 ? "" : "s"}`);
  $("marks-count").textContent = counts.length ? `(${counts.join(" · ")})` : "";
  $("marks-help").hidden = marks.length > 0;
  $("marks-help").textContent = current?.copy
    ? "No marks yet. Open the saved copy, select text to mark it, or draw with ✎."
    : "No marks yet.";
  $("no-highlights").hidden = typeof CSS !== "undefined" && "highlights" in CSS;
  $("no-highlights").textContent = "This iPad cannot show highlights. Update iPadOS; your marks are still saved.";
  // Keep a note being written, and the cursor in it, across redraws.
  const typing = document.activeElement?.classList.contains("note-input") ? document.activeElement : null;
  const caret = typing ? [typing.selectionStart, typing.selectionEnd] : null;
  $("marks-list").replaceChildren(...textMarks.map(markItem));
  if (caret) {
    const input = $("marks-list").querySelector(".note-input");
    if (input) {
      input.focus({ preventScroll: true });
      input.setSelectionRange(...caret);
    }
  }
  $("ink-label").hidden = !drawings.length;
  $("ink-list").replaceChildren(...drawings.map(drawingItem));
}

function markItem(mark) {
  const item = el("li", { className: "mark" });
  item.style.setProperty("--mark", `var(--mark-${MARK_COLORS.includes(mark.color) ? mark.color : "yellow"})`);
  const quote = current?.copy
    ? el("a", { className: "quote", href: copyLink(current.id, `#mark=${mark.id}`), textContent: mark.quote, title: "Show it on the saved copy" })
    : el("p", { className: "quote", textContent: mark.quote });
  item.append(quote);

  if (editing && editing.id === mark.id) {
    const input = el("textarea", { className: "note-input", rows: 3, maxLength: 4000, placeholder: "Your note", value: editing.draft });
    input.setAttribute("aria-label", "Note for this mark");
    input.addEventListener("input", () => { editing.draft = input.value; });
    input.addEventListener("focus", () => setTimeout(() => input.scrollIntoView({ block: "center", behavior: "smooth" }), 300));
    const save = button("Save", () => changeMark(mark, { note: input.value }), "primary");
    const cancel = button("Cancel", () => { editing = null; renderMarks(); });
    item.append(el("div", { className: "note-edit" }, input, el("div", { className: "row" }, save, cancel)));
  } else if (mark.note) {
    item.append(el("p", { className: "note", textContent: mark.note }));
  }

  const ask = button("Ask", () => askAbout(mark));
  ask.title = "Ask a question about this passage";
  const note = button(mark.note ? "Edit note" : "Add note", () => {
    editing = { id: mark.id, draft: mark.note || "" };
    renderMarks();
    $("marks-list").querySelector(".note-input")?.focus();
  });
  const swatches = MARK_COLORS.map((color) => {
    const swatch = button("", () => { if (color !== mark.color) changeMark(mark, { color }); }, "swatch");
    swatch.style.setProperty("--swatch", `var(--mark-${color})`);
    swatch.title = `Colour: ${color}`;
    swatch.setAttribute("aria-label", `Colour ${color}`);
    swatch.setAttribute("aria-pressed", String(color === mark.color));
    return swatch;
  });
  const remove = button("✕", () => deleteMark(mark), "delete");
  remove.title = "Delete this mark";
  remove.setAttribute("aria-label", "Delete this mark");
  item.append(el("div", { className: "row" }, ask, note, el("span", { className: "swatches" }, ...swatches), el("span", { className: "spacer" }), remove));
  return item;
}

// Strokes on the same surface drawn within a minute of each other make one drawing.
function groupInk(list) {
  const groups = [];
  for (const mark of [...list].sort((a, b) => a.id - b.id)) {
    const at = Date.parse(mark.created_at) || 0;
    const surface = mark.anchor?.surface === "copy" ? "copy" : "page";
    const last = groups[groups.length - 1];
    if (last && last.surface === surface && at - last.until <= 60_000) {
      last.marks.push(mark);
      last.until = at;
    } else {
      groups.push({ marks: [mark], until: at, surface });
    }
  }
  return groups;
}

function drawingItem(group) {
  const item = el("li", { className: "mark drawing" });
  const count = group.marks.length;
  const title = el("p", { className: "quote" });
  for (const color of new Set(group.marks.map((mark) => mark.color))) {
    const dot = el("span", { className: "ink-dot" });
    dot.style.setProperty("--ink", `var(--ink-${INK_COLORS.includes(color) ? color : "red"})`);
    title.append(dot);
  }
  const where = isPdf(current) ? "" : group.surface === "copy" ? " on the saved copy" : " on the page";
  title.append(document.createTextNode(`Drawing${where} · ${count} stroke${count === 1 ? "" : "s"}`));
  item.append(title);
  const quote = group.marks.map((mark) => mark.quote).find(Boolean);
  if (quote) item.append(el("p", { className: "near", textContent: `By “${quote}”` }));
  const row = el("div", { className: "row" });
  const show = () => el("a", { className: "button", href: copyLink(current.id, `#ink=${group.marks.map((mark) => mark.id).join(",")}`), textContent: "Show" });
  if (group.surface === "copy" && current?.copy) {
    row.append(show());
  } else if (group.surface === "page") {
    // Drawn on the live page: the copy shows it too where its text is found there.
    const byText = Boolean(current?.copy) && group.marks.some((mark) => mark.anchor?.text);
    row.append(el("span", { className: "where", textContent: byText ? "Also on the copy, by its text." : "Only on the page, on the PC." }));
    if (byText) row.append(show());
  }
  const remove = button("✕", () => deleteDrawing(group), "delete");
  remove.title = "Delete this drawing";
  remove.setAttribute("aria-label", "Delete this drawing");
  row.append(el("span", { className: "spacer" }), remove);
  item.append(row);
  return item;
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
}

async function deleteMark(mark) {
  if (!confirm(mark.note ? "Delete this mark and its note?" : "Delete this mark?")) return;
  const id = current?.id;
  try {
    await api(`/api/study/sessions/${id}/marks/${mark.id}`, { method: "DELETE" });
  } catch (error) {
    if (error.status !== 404) return notify(error.message);
  }
  if (current?.id !== id) return;
  marks = marks.filter((item) => item.id !== mark.id);
  if (editing?.id === mark.id) editing = null;
  renderMarks();
}

async function deleteDrawing(group) {
  const count = group.marks.length;
  if (!confirm(count > 1 ? `Delete this drawing (${count} strokes)?` : "Delete this drawing?")) return;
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
}

// "Ask" on a mark: the next question is about that passage.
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

// ---------- studying a PDF from this device ----------

// The text of a PDF, page by page, read here with PDF.js (as the extension does).
async function pdfText(bytes, progress) {
  const pdfjs = await import("/study/vendor/pdfjs/pdf.min.mjs");
  pdfjs.GlobalWorkerOptions.workerSrc = "/study/vendor/pdfjs/pdf.worker.min.mjs";
  const doc = await pdfjs.getDocument({
    data: bytes,
    isEvalSupported: false,
    cMapUrl: "/study/vendor/pdfjs/cmaps/",
    cMapPacked: true,
    standardFontDataUrl: "/study/vendor/pdfjs/standard_fonts/",
  }).promise;
  try {
    const parts = [];
    for (let n = 1; n <= doc.numPages; n += 1) {
      progress(`Reading page ${n} of ${doc.numPages}…`, n - 1, doc.numPages);
      const content = await (await doc.getPage(n)).getTextContent();
      parts.push(content.items.map((item) => (item.str || "") + (item.hasEOL ? "\n" : "")).join(""));
    }
    const meta = await doc.getMetadata().catch(() => null);
    return { text: parts.join("\n\n"), title: (meta?.info?.Title || "").trim() };
  } finally {
    doc.destroy();
  }
}

// The file must be a PDF of at most 60 MB; its bytes, for PDF.js.
async function readPdf(file) {
  if (file.size > MAX_COPY_BYTES) throw new Error("This PDF is over 60 MB.");
  const bytes = new Uint8Array(await file.arrayBuffer());
  if (String.fromCharCode(...bytes.slice(0, 5)) !== "%PDF-") throw new Error("This file is not a PDF.");
  return bytes;
}

function progress(text, done = null, total = null) {
  $("upload").hidden = !text;
  $("upload-text").textContent = text;
  const bar = $("upload-progress");
  if (done == null) bar.removeAttribute("value");
  else {
    bar.max = total;
    bar.value = done;
  }
}

function busy(on) {
  for (const id of ["pdf-file", "add-pdf-file"]) $(id).disabled = on;
  $("pdf-pick").classList.toggle("disabled", on);
  $("add-pdf").classList.toggle("disabled", on);
}

async function studyPdf(file) {
  notify("");
  busy(true);
  progress("Opening the PDF…");
  let session;
  try {
    const bytes = await readPdf(file);
    const { text, title } = await pdfText(bytes, progress); // PDF.js keeps the bytes; the File is sent
    if (!text.trim()) throw new Error("This PDF has no text to read: it may be scanned pages.");
    const name = String(file.name || "").replace(/[\x00-\x1f\x7f]/g, "");
    progress("Starting the session…");
    session = await api("/api/study/sessions", {
      method: "POST",
      body: { title: title || name.replace(/\.pdf$/i, "") || "PDF", url: `upload:${name}`.slice(0, 300), text },
    });
  } catch (error) {
    progress("");
    notify(error.message);
    busy(false);
    return;
  }
  progress("Sending the PDF…");
  try {
    await api(`/api/study/sessions/${session.id}/copy?kind=pdf`, { method: "PUT", pdf: file });
  } catch (error) {
    remember(`The PDF was not kept: ${error.message} Add it again below.`);
  }
  location.href = `/study?session=${session.id}`;
}

async function addPdf(file) {
  if (!current) return;
  notify("");
  busy(true);
  progress("Sending the PDF…");
  try {
    await readPdf(file);
    const saved = await api(`/api/study/sessions/${current.id}/copy?kind=pdf`, { method: "PUT", pdf: file });
    current.copy = saved.copy;
    renderCopyRow();
    renderMarks();
  } catch (error) {
    notify(`The PDF was not kept: ${error.message}`);
  } finally {
    progress("");
    busy(false);
  }
}

// ---------- wiring ----------

$("pdf-file").addEventListener("change", async () => {
  const file = $("pdf-file").files[0];
  if (file) await studyPdf(file);
  $("pdf-file").value = "";
  busy(false);
});
$("add-pdf-file").addEventListener("change", async () => {
  const file = $("add-pdf-file").files[0];
  if (file) await addPdf(file);
  $("add-pdf-file").value = "";
});
$("deeper").addEventListener("click", () => sendTurn("deeper"));
$("make-map").addEventListener("click", () => sendTurn("mindmap"));
$("ask-about-clear").addEventListener("click", clearAsk);
$("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("question").value.trim();
  if (!text) return $("question").focus();
  $("ask").disabled = true;
  if (await sendTurn("question", text)) {
    $("question").value = "";
    clearAsk();
  } else {
    $("ask").disabled = current?.status === "working";
  }
});

// Back here from the copy (Safari may show this page from its cache): marks may be new.
addEventListener("pageshow", (event) => {
  if (event.persisted && current) {
    refreshSession();
    loadMarks();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && current) {
    refreshSession();
    loadMarks();
  }
});

notify(recall());
if (/^[0-9a-f]{32}$/.test(sessionId)) {
  openSession(sessionId);
} else {
  if (sessionId) notify("This link does not name a study session.");
  showList();
}
