// Headless Chrome check of the study page for the iPad (/study and /study/copy.html)
// against a throwaway server with seeded sessions. Started by run.sh, inside Docker.
import { readFileSync, writeFileSync } from "node:fs";
import puppeteer, { KnownDevices } from "puppeteer";

const SERVER = "http://scw-server:8765";
const TOKEN = "e2e-token";
const OUT = "/home/pptruser/out";
const PAGES = "/home/pptruser/pages";
const PORTRAIT = KnownDevices["iPad Pro 11"];
const LANDSCAPE = KnownDevices["iPad Pro 11 landscape"];
const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (path, init = {}) => {
  const res = await fetch(SERVER + path, { ...init, headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json", ...(init.headers || {}) } });
  return res.status === 204 ? null : res.json();
};
const sessions = await api("/api/study/sessions");
const pdfSession = sessions.find((s) => s.url === "upload:notes.pdf");
const plainSession = sessions.find((s) => s.url.startsWith("https://"));
const marksOf = (id) => api(`/api/study/sessions/${id}/marks`);
const textMarks = async (id) => (await marksOf(id)).filter((m) => m.kind === "text");
const inkMarks = async (id) => (await marksOf(id)).filter((m) => m.kind === "ink");

// Throwaway files for the upload checks: not a PDF, and a PDF without any text.
writeFileSync("/tmp/fake.pdf", "This is plain text, not a PDF.\n");
{
  const parts = ["%PDF-1.4\n"];
  const offsets = [];
  const add = (body) => { offsets.push(parts.join("").length); parts.push(body); };
  const stream = "0 0 1 rg 100 100 200 200 re f\n";
  add("1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n");
  add("2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n");
  add("3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n");
  add(`4 0 obj\n<< /Length ${stream.length} >>\nstream\n${stream}endstream\nendobj\n`);
  const xref = parts.join("").length;
  parts.push(`xref\n0 5\n0000000000 65535 f \n${offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n \n`).join("")}trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
  writeFileSync("/tmp/scanned.pdf", parts.join(""));
}

const browser = await puppeteer.launch({ headless: true, protocolTimeout: 45000, args: ["--no-sandbox"] });
const context = await browser.createBrowserContext();
const page = await context.newPage();

// Everything that could go wrong quietly: page errors, console errors, Content-Security-
// Policy violations, and any request that leaves the mini PC.
const errors = [];
const violations = [];
const outside = [];
let expectFailures = false; // while a save is refused on purpose
page.on("pageerror", (e) => errors.push(`pageerror ${page.url()}: ${e.message}`));
page.on("console", (m) => {
  if (m.type() !== "error") return;
  if (expectFailures && /Failed to load resource/.test(m.text())) return;
  errors.push(`console ${page.url()}: ${m.text()}`);
});
page.on("workercreated", (worker) => {
  worker.on("console", (m) => { if (m.type() === "error") errors.push(`worker console: ${m.text()}`); });
});
page.on("request", (request) => {
  const url = request.url();
  if (!url.startsWith(SERVER + "/") && !/^(data|blob):/.test(url)) outside.push(url);
});
await page.exposeFunction("reportViolation", (text) => violations.push(text));
await page.evaluateOnNewDocument(() => {
  document.addEventListener("securitypolicyviolation", (e) => {
    globalThis.reportViolation(`${e.violatedDirective} ${e.blockedURI} at ${e.sourceFile}:${e.lineNumber}`);
  });
});
const requests = [];
page.on("request", (request) => {
  if (request.method() !== "GET") requests.push({ method: request.method(), url: request.url(), body: request.postData() });
});
const lastRequest = (method, part) => [...requests].reverse().find((r) => r.method === method && r.url.includes(part));

await page.emulate(PORTRAIT);
const cdp = await page.createCDPSession();

// ---------- sign in, the words page links here ----------
await page.goto(SERVER + "/study", { waitUntil: "load" });
check("/study sends you to sign in first", new URL(page.url()).pathname === "/login", page.url());
await page.type("#token", TOKEN);
await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.click("button[type=submit], #login button")]);
check("signed in, on the words page", new URL(page.url()).pathname === "/", page.url());
const studyTab = await page.$("#tab-study");
check("the words page links to the study page", Boolean(studyTab));
await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.tap("#tab-study")]);
check("the link opens /study", new URL(page.url()).pathname === "/study", page.url());
const env = await page.evaluate(() => ({ secure: isSecureContext, coarse: matchMedia("(pointer: coarse)").matches, touch: navigator.maxTouchPoints }));
check("not a secure context, as on the iPad", env.secure === false, JSON.stringify(env));
check("a coarse pointer, as on the iPad", env.coarse === true, JSON.stringify(env));

// ---------- the list ----------
await page.waitForSelector("#sessions a.session");
const list = await page.$$eval("#sessions a.session", (links) => links.map((a) => ({ text: a.textContent, href: a.getAttribute("href") })));
check("the list shows the seeded sessions", list.length === 3 && list.some((l) => l.text.includes("Cell biology notes")), JSON.stringify(list));
check("a session without a copy says so", list.find((l) => l.text.includes("A web page"))?.text.includes("no saved copy"));
check("the PDF session says PDF", / · PDF$/.test(list.find((l) => l.text.includes("Cell biology"))?.text || ""));
await page.screenshot({ path: `${OUT}/list-portrait.png` });

// The session made on the PC with no copy.
await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.tap(`a[href="/study?session=${plainSession.id}"]`)]);
await page.waitForFunction(() => document.querySelector("#copy-info").textContent.length > 0);
async function noCopy() {
  return page.evaluate(() => ({ info: document.querySelector("#copy-info").textContent, open: !document.querySelector("#open-copy").hidden, add: !document.querySelector("#add-pdf").hidden }));
}
{
  const state = await noCopy();
  check("the no-copy text and no Open button", state.info.startsWith("No saved copy yet. Save one on the PC") && !state.open && !state.add, JSON.stringify(state));
  // The web page the session was made from opens in a new tab, from a 44 px button.
  const link = await page.$eval("#open-page", (a) => {
    const r = a.getBoundingClientRect();
    return { hidden: a.hidden, href: a.getAttribute("href"), target: a.target, rel: a.rel, text: a.textContent, w: r.width, h: r.height };
  });
  check("a web session links to its page in a new tab", !link.hidden && link.href === plainSession.url && link.target === "_blank" &&
    link.rel === "noopener noreferrer" && link.text === "Open the web page" && link.w >= 44 && link.h >= 44, JSON.stringify(link));
  await page.screenshot({ path: `${OUT}/session-web-page.png` });
  // Only an http(s) address becomes a link: the server keeps any address it is given.
  const real = await api(`/api/study/sessions/${plainSession.id}`);
  const links = {};
  for (const url of ["javascript:alert(1)", " javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<b>x</b>", "vbscript:x", "//evil.example/", "HTTPS://Example.org/Page"]) {
    const answer = (request) => {
      if (request.url().endsWith(`/api/study/sessions/${plainSession.id}`)) request.respond({ status: 200, contentType: "application/json", body: JSON.stringify({ ...real, url }) });
      else request.continue();
    };
    await page.setRequestInterception(true);
    page.on("request", answer);
    await page.reload({ waitUntil: "load" });
    await page.waitForFunction(() => document.querySelector("#copy-info").textContent.length > 0);
    links[url] = await page.$eval("#open-page", (a) => (a.hidden ? null : a.href));
    page.off("request", answer);
    await page.setRequestInterception(false);
  }
  check("only an http(s) address becomes the page's link", Object.entries(links).every(([url, href]) => (url.startsWith("HTTPS") ? href === "https://example.org/Page" : href === null)), JSON.stringify(links));
  await page.reload({ waitUntil: "load" });
  await page.waitForFunction(() => document.querySelector("#copy-info").textContent.length > 0);
}

// ---------- the session with a PDF ----------
await page.goto(`${SERVER}/study?session=${pdfSession.id}`, { waitUntil: "load" });
await page.waitForSelector("#messages .message");
const view = await page.evaluate(() => ({
  heading: document.querySelector("#heading").textContent,
  strong: document.querySelector("#messages .body strong")?.textContent,
  outline: [...document.querySelectorAll("#messages .mm-outline strong")].map((s) => s.textContent),
  open: document.querySelector("#open-copy").textContent,
  openHidden: document.querySelector("#open-copy").hidden,
  marks: document.querySelectorAll("#marks-list li").length,
  drawings: document.querySelectorAll("#ink-list li").length,
  show: [...document.querySelectorAll("#ink-list a.button")].map((a) => a.textContent),
}));
check("the answer is rendered from Markdown", view.strong === "mitochondria", JSON.stringify(view));
check("the mind map shows as an outline", view.outline.includes("Energy") && view.outline.includes("Mitochondria"), JSON.stringify(view.outline));
check("the copy row offers the PDF", view.open === "Open the PDF" && !view.openHidden);
check("an uploaded PDF has no web page to open", await page.$eval("#open-page", (a) => a.hidden && !a.hasAttribute("href")));
check("the marks list has the seeded mark and drawing", view.marks === 1 && view.drawings === 1, JSON.stringify(view));
check("a drawing on the copy has Show", view.show.includes("Show"));
await page.screenshot({ path: `${OUT}/session-portrait.png`, fullPage: true });

// More detail and a question send their turns.
await page.tap("#deeper");
await sleep(500);
let sent = lastRequest("POST", "/turns");
check("More detail asks for kind deeper", sent && JSON.parse(sent.body).kind === "deeper", sent?.body);
await page.waitForFunction(() => !document.querySelector("#ask").disabled, { timeout: 20000 }).catch(() => {});
await page.evaluate(() => [...document.querySelectorAll("#marks-list button")].find((b) => b.textContent === "Ask").click());
await page.type("#question", "What is ATP for?");
await page.tap("#ask");
await sleep(600);
sent = lastRequest("POST", "/turns");
const asked = sent ? JSON.parse(sent.body) : {};
check("a question is sent with its text", asked.kind === "question" && asked.text === "What is ATP for?", sent?.body);
check("Ask on a mark sends its passage", asked.quote === "powerhouse of the cell", asked.quote);
await page.waitForFunction(() => !document.querySelector("#ask").disabled, { timeout: 20000 }).catch(() => {});

// Notes and colours from the list.
await page.evaluate(() => [...document.querySelectorAll("#marks-list button")].find((b) => b.textContent === "Edit note").click());
await page.waitForSelector("#marks-list textarea");
await page.$eval("#marks-list textarea", (t) => { t.value = ""; });
await page.type("#marks-list textarea", "Edited on the iPad");
await page.evaluate(() => [...document.querySelectorAll("#marks-list button")].find((b) => b.textContent === "Save").click());
await sleep(600);
await page.tap('#marks-list .swatch[aria-label="Colour pink"]');
await sleep(600);
let seeded = (await textMarks(pdfSession.id))[0];
check("a note edited in the list is kept", seeded.note === "Edited on the iPad", seeded.note);
check("a colour changed in the list is kept", seeded.color === "pink", seeded.color);
check("the list shows the note", await page.$eval("#marks-list .note", (p) => p.textContent) === "Edited on the iPad");

// ---------- the saved copy ----------
const viewerUrl = `${SERVER}/study/copy.html?session=${pdfSession.id}`;
await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.tap("#open-copy")]);
check("Open the PDF goes to the viewer", page.url() === viewerUrl, page.url());
await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
await page.waitForFunction(() => CSS.highlights.size > 0, { timeout: 10000 }).catch(() => {});
const shown = await page.evaluate(() => ({
  canvases: [...document.querySelectorAll(".page canvas")].map((c) => c.width * c.height),
  spans: document.querySelectorAll(".textLayer span").length,
  highlights: Object.fromEntries([...CSS.highlights].map(([name, hl]) => [name, [...hl].map((r) => r.toString())])),
  fonts: document.fonts.size,
  status: document.querySelector("#status").hidden,
  title: document.querySelector("#title").textContent,
  back: document.querySelector("#back").getAttribute("href"),
}));
check("the PDF is drawn", shown.canvases.length === 2 && shown.canvases.every((n) => n > 0), JSON.stringify(shown.canvases));
check("its text lies over it", shown.spans > 4, String(shown.spans));
check("the seeded mark is painted", shown.highlights["study-companion-pink"]?.[0] === "powerhouse of the cell", JSON.stringify(shown.highlights));
check("PDF.js loaded its fonts", shown.fonts > 0, String(shown.fonts));
check("Back goes to the session", shown.back === `/study?session=${pdfSession.id}`);
let ink = await page.evaluate(() => globalThis.__studyCompanionInk.state());
check("the seeded stroke is on the copy", ink.strokes.length === 1 && !ink.strokes[0].hidden, JSON.stringify(ink.strokes));
await page.screenshot({ path: `${OUT}/viewer-portrait.png` });

// Select text with no mouse (as a finger does on iOS): the Mark button comes by itself.
async function selectText(text) {
  await page.evaluate((wanted) => {
    getSelection().removeAllRanges();
    for (const span of document.querySelectorAll(".textLayer span")) {
      const node = span.firstChild;
      const at = node?.nodeType === 3 ? node.data.indexOf(wanted) : -1;
      if (at < 0) continue;
      span.scrollIntoView({ block: "center" });
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + wanted.length);
      getSelection().addRange(range);
      return;
    }
    throw new Error(`no ${wanted}`);
  }, text);
}
const markerBox = () => page.evaluate(() => {
  const host = document.querySelector("study-companion-marker");
  if (!host || getComputedStyle(host).display === "none") return null;
  const r = host.getBoundingClientRect();
  return { x: r.left, y: r.top, w: r.width, h: r.height };
});
await selectText("glucose into ATP");
await sleep(1000);
let box = await markerBox();
check("a selection made without a mouse brings the Mark button", Boolean(box), JSON.stringify(box));
const before = (await textMarks(pdfSession.id)).length;
if (box) await page.touchscreen.tap(box.x + 30, box.y + box.h / 2);
await sleep(1000);
let texts = await textMarks(pdfSession.id);
const marked = texts.find((m) => m.quote === "glucose into ATP");
check("tapping Mark saves the passage", texts.length === before + 1 && Boolean(marked), JSON.stringify(texts.map((m) => m.quote)));
check("then offers a note", await page.$eval("#marked", (e) => !e.hidden));
await page.screenshot({ path: `${OUT}/viewer-marked.png` });
await page.tap("#marked-note");
await page.type("#marked-input", "Energy currency");
await page.tap("#marked-save");
await sleep(1200);
texts = await textMarks(pdfSession.id);
check("a note added on the copy is kept", texts.find((m) => m.id === marked?.id)?.note === "Energy currency");

// A finger draws while no pen has been seen on this device.
const ids = async () => (await inkMarks(pdfSession.id)).map((m) => m.id);
const touch = (type, points) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y], id) => ({ x, y, id, radiusX: 8, radiusY: 8, force: 1 })) });
async function fingerDrag(from, to, steps = 10) {
  await touch("touchStart", [from]);
  for (let i = 1; i <= steps; i += 1) await touch("touchMove", [[from[0] + ((to[0] - from[0]) * i) / steps, from[1] + ((to[1] - from[1]) * i) / steps]]);
  await touch("touchEnd", []);
}
const penAt = (type, x, y, force) => cdp.send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, pointerType: "pen", force });
async function penStroke(x, y, length = 160) {
  await penAt("mousePressed", x, y, 0.1);
  for (let i = 1; i <= 12; i += 1) await penAt("mouseMoved", x + (i * length) / 12, y + Math.sin(i / 2) * 8, 0.1 + i * 0.07);
  await penAt("mouseReleased", x + length, y, 0);
}
await page.evaluate(() => scrollTo(0, 0));
await page.evaluate(() => localStorage.removeItem("studyCompanion.penSeen"));
await page.reload({ waitUntil: "load" });
await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
await page.waitForFunction(() => globalThis.__studyCompanionInk?.state().strokes.length > 0, { timeout: 10000 });
// Draw mode by tapping the ✎ toggle at the right edge (in a closed shadow root: by its place).
const toggleAt = await cdpBox("study-companion-ink", (node) => node.attributes.includes("toggle"));
if (toggleAt) await page.touchscreen.tap(toggleAt.x + toggleAt.w / 2, toggleAt.y + toggleAt.h / 2);
await sleep(300);
check("tapping ✎ turns draw mode on", await page.evaluate(() => globalThis.__studyCompanionInk.state().on), JSON.stringify(toggleAt));
let had = await ids();
await fingerDrag([200, 500], [400, 540]);
await sleep(1200);
let now = await ids();
check("before any pen, a finger draws", now.length === had.length + 1, `${had.length} -> ${now.length}`);

// The pen, with pressure.
had = now;
await penStroke(200, 600);
await sleep(1200);
now = await ids();
const penned = (await inkMarks(pdfSession.id)).find((m) => !had.includes(m.id));
const pressures = (penned?.anchor?.points || []).filter((_, i) => i % 3 === 2);
check("a pen stroke is saved on the copy", now.length === had.length + 1 && penned?.anchor?.surface === "copy", JSON.stringify(penned?.anchor?.element));
check("with its pressure", Math.max(...pressures) - Math.min(...pressures) > 0.4, JSON.stringify(pressures));
check("the pen is remembered", await page.evaluate(() => localStorage.getItem("studyCompanion.penSeen")) === "yes");

// After the pen, a finger scrolls and does not draw.
had = now;
const y0 = await page.evaluate(() => scrollY);
await fingerDrag([400, 900], [400, 500]);
await sleep(1000);
now = await ids();
const y1 = await page.evaluate(() => scrollY);
check("after a pen, a finger does not draw", now.length === had.length, `${had.length} -> ${now.length}`);
check("after a pen, a finger scrolls", y1 > y0 + 200, `${y0} -> ${y1}`);

// A palm resting while the pen is down: no scroll, no stroke.
await penAt("mousePressed", 250, 300, 0.4);
await fingerDrag([600, 900], [600, 600]);
await penAt("mouseMoved", 300, 310, 0.5);
await penAt("mouseReleased", 320, 310, 0);
await sleep(1200);
const y2 = await page.evaluate(() => scrollY);
const afterPalm = await ids();
check("a palm with the pen down does not scroll", y2 === y1, `${y1} -> ${y2}`);
check("a palm with the pen down does not draw (the pen does)", afterPalm.length === now.length + 1, `${now.length} -> ${afterPalm.length}`);

// The ink bar's buttons still take a finger after the pen.
const doneAt = await cdpBox("study-companion-ink", (node) => node.attributes.includes("done"));
if (doneAt) await page.touchscreen.tap(doneAt.x + doneAt.w / 2, doneAt.y + doneAt.h / 2);
await sleep(300);
check("a finger on Done ends draw mode, also after the pen", !(await page.evaluate(() => globalThis.__studyCompanionInk.state().on)), JSON.stringify(doneAt));

// A reload shows it all again.
await page.reload({ waitUntil: "load" });
await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
await page.waitForFunction((n) => globalThis.__studyCompanionInk?.state().strokes.length >= n, { timeout: 10000 }, afterPalm.length).catch(() => {});
ink = await page.evaluate(() => globalThis.__studyCompanionInk.state());
const found = await page.evaluate(() => globalThis.__studyCompanionMarks.state().found.length);
check("after a reload every stroke is back", ink.strokes.length === afterPalm.length && ink.strokes.every((s) => !s.hidden), `${ink.strokes.length} of ${afterPalm.length}`);
check("after a reload both text marks are back", found === 2, String(found));
const tags = await cdpCount("study-companion-ink", (node) => node.attributes.includes("note-tag"));
check("the notes show as tags on the copy", tags === 2, String(tags));

// A save the mini PC refuses: the warning, and Back asks first.
await page.setRequestInterception(true);
const refuse = (request) => {
  if (request.isInterceptResolutionHandled()) return;
  if (request.method() === "POST" && request.url().endsWith("/marks")) {
    request.respond({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Refused for the check." }) });
  } else request.continue();
};
page.on("request", refuse);
expectFailures = true;
await page.evaluate(() => { scrollTo(0, 0); globalThis.__studyCompanionInk.setMode(true); });
await penStroke(200, 700, 100);
await sleep(1200);
ink = await page.evaluate(() => globalThis.__studyCompanionInk.state());
check("a refused stroke is counted as not saved", ink.unsaved === 1 && /Refused/.test(ink.error), JSON.stringify({ unsaved: ink.unsaved, error: ink.error }));
const warning = await cdpBox("study-companion-ink", (node) => node.attributes.includes("unsaved"));
check("the red warning shows", Boolean(warning && warning.w > 0), JSON.stringify(warning));
await page.evaluate(() => globalThis.__studyCompanionInk.setMode(false));
await page.screenshot({ path: `${OUT}/viewer-unsaved.png` });
let dialog = null;
page.once("dialog", async (d) => { dialog = d.message(); await d.dismiss(); });
await page.tap("#back");
await sleep(600);
check("Back asks before leaving a stroke not saved", /not saved yet/.test(dialog || ""), dialog);
check("and stays when told to", page.url() === viewerUrl, page.url());
page.off("request", refuse);
await page.setRequestInterception(false);
expectFailures = false;
const retryAt = await cdpBox("study-companion-ink", (node) => node.nodeName === "BUTTON" && node.text === "Try again");
if (retryAt) await page.touchscreen.tap(retryAt.x + retryAt.w / 2, retryAt.y + retryAt.h / 2);
await sleep(1500);
ink = await page.evaluate(() => globalThis.__studyCompanionInk.state());
check("Try again saves it", ink.unsaved === 0 && (await ids()).length === afterPalm.length + 1, JSON.stringify({ unsaved: ink.unsaved, retryAt }));

// #mark= and #ink= show what they name.
await page.goto(`${viewerUrl}#mark=${marked?.id}`, { waitUntil: "load" });
await page.waitForFunction(() => CSS.highlights.has("study-companion-focus"), { timeout: 12000 }).catch(() => {});
check("#mark= shows the mark", await page.evaluate(() => CSS.highlights.has("study-companion-focus") && [...CSS.highlights.get("study-companion-focus")][0]?.toString() === "glucose into ATP"));
const seededInk = (await inkMarks(pdfSession.id))[0].id;
await page.goto(`${SERVER}/study`, { waitUntil: "load" }); // a real load, not a hash change
await page.goto(`${viewerUrl}#ink=${seededInk}`, { waitUntil: "load" });
await page.waitForFunction(() => scrollY > 500, { timeout: 12000 }).catch(() => {});
check("#ink= scrolls to the drawing on page two", await page.evaluate(() => scrollY > 500), String(await page.evaluate(() => scrollY)));

// Ask from the copy.
await page.evaluate(() => scrollTo(0, 0));
await selectText("Ribosomes read messenger RNA");
await sleep(800);
await page.tap("#ask-open");
const quoteShown = await page.$eval("#ask-quote", (p) => p.textContent);
check("Ask shows the selected passage", quoteShown.includes("Ribosomes read messenger RNA"), quoteShown);
await page.screenshot({ path: `${OUT}/viewer-ask.png` });
await page.type("#ask-text", "Where are ribosomes?");
await page.waitForFunction(() => true);
await Promise.all([page.waitForNavigation({ waitUntil: "load", timeout: 20000 }).catch(() => {}), page.tap("#ask-send")]);
sent = lastRequest("POST", "/turns");
const fromCopy = sent ? JSON.parse(sent.body) : {};
check("the question goes with its passage", fromCopy.quote === "Ribosomes read messenger RNA" && fromCopy.text === "Where are ribosomes?", sent?.body);
const askError = await page.evaluate(() => document.querySelector("#ask-error")?.textContent || "");
check("and you are back on the session", page.url() === `${SERVER}/study?session=${pdfSession.id}`, `${page.url()} ${askError}`);

// The session page lists the pen strokes.
await page.waitForSelector("#ink-list li");
const drawings = await page.$$eval("#ink-list li", (items) => items.map((li) => li.textContent));
check("the pen strokes appear in the marks list", drawings.some((t) => /Drawing · \d+ strokes/.test(t)), JSON.stringify(drawings));

// ---------- the mind map made from the marks ----------
// The seeded mark and the one made on the copy above are under "Cell energy" (the copy
// found it: the PDF's larger line); one more is added under "Page two". The keywords come
// from a fake model (tests/browser/fake_model.py).
{
  const glucose = (await textMarks(pdfSession.id)).find((m) => m.quote === "glucose into ATP");
  check("map: a mark made on the copy takes the PDF's larger line above it as its heading", glucose?.anchor?.heading?.text === "Cell energy" && glucose.anchor.heading.level === 0, JSON.stringify(glucose?.anchor));
  const ribosomes = await api(`/api/study/sessions/${pdfSession.id}/marks`, { method: "POST", body: JSON.stringify({
    kind: "text", quote: "Ribosomes read messenger RNA", color: "blue", note: "They build the proteins",
    anchor: { prefix: "", suffix: " and build proteins.", heading: { text: "Page two", level: 0 } },
  }) });
  const seededMark = (await textMarks(pdfSession.id)).find((m) => m.quote === "powerhouse of the cell");
  await page.goto(`${SERVER}/study?session=${pdfSession.id}`, { waitUntil: "load" });
  await page.waitForSelector("#marks-list li");
  await sleep(400);
  check("map: the button says Mind map", (await page.$eval("#make-map", (b) => b.textContent)) === "Mind map" && !(await page.$eval("#make-map", (b) => b.disabled)));
  await page.tap("#make-map");
  await page.waitForFunction(() => document.querySelector("#map-outline .mm-mark"), { timeout: 8000 }).catch(() => {});
  const posted = lastRequest("POST", "/map");
  check("map: tapping Mind map asks the mini PC for it", Boolean(posted) && posted.url.endsWith(`/api/study/sessions/${pdfSession.id}/map`), posted?.url);
  await page.waitForFunction(() => document.querySelector("#map-status").hidden, { timeout: 15000, polling: 200 }).catch(() => {});
  const mapOf = () => page.evaluate(() => [...document.querySelectorAll("#map-outline details.mm-branch")].map((d) => ({
    label: d.querySelector("summary strong").textContent, heading: d.querySelector(".mm-heading").textContent, open: d.open,
    children: [...d.querySelectorAll(".mm-mark")].map((b) => ({ id: Number(b.dataset.markId), label: b.querySelector(".mm-label").textContent, title: b.title })),
  })));
  let map = await mapOf();
  check("map: two headings in order, their marks under them", JSON.stringify(map.map((b) => [b.label, b.children.map((c) => c.id)])) ===
    JSON.stringify([["cell energy", [seededMark.id, glucose.id]], ["page two", [ribosomes.id]]]), JSON.stringify(map));
  check("map: keywords from the model, and the full text and note as the tooltip", map[0]?.children[1]?.label === "glucose into" && map[1]?.children[0]?.title === "Ribosomes read messenger RNA\n\nNote: They build the proteins",
    JSON.stringify(map.map((b) => b.children)));
  check("map: the button now says Update map", (await page.$eval("#make-map", (b) => b.textContent)) === "Update map");
  await page.screenshot({ path: `${OUT}/map-portrait.png`, fullPage: true });
  // A tap shows the passage in full, with its note and a link to it in the PDF.
  await page.$eval(`#map-outline .mm-mark[data-mark-id="${glucose.id}"]`, (b) => b.scrollIntoView({ block: "center" }));
  await page.tap(`#map-outline .mm-mark[data-mark-id="${glucose.id}"]`);
  await sleep(300);
  const opened = await page.$eval(`#map-outline .mm-mark[data-mark-id="${glucose.id}"]`, (b) => {
    const more = b.nextElementSibling;
    const link = more.querySelector("a.button");
    const r = b.getBoundingClientRect();
    return { shown: !more.hidden, quote: more.querySelector("blockquote").textContent, note: more.querySelector(".mm-note")?.textContent, link: link?.getAttribute("href"), text: link?.textContent, h: r.height };
  });
  check("map: tapping a passage shows its full text and note", opened.shown && opened.quote === "glucose into ATP" && opened.note === "Energy currency" && opened.h >= 44, JSON.stringify(opened));
  check("map: …with a link to it in the PDF", opened.link === `/study/copy.html?session=${pdfSession.id}#mark=${glucose.id}` && opened.text === "Open in the PDF", JSON.stringify(opened));
  await page.screenshot({ path: `${OUT}/map-open.png` });
  await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.tap(`#map-outline .mm-mark[data-mark-id="${glucose.id}"] + .mm-more a.button`)]);
  await page.waitForFunction(() => CSS.highlights.has("study-companion-focus"), { timeout: 12000 }).catch(() => {});
  check("map: Open goes to the mark in the PDF", page.url().endsWith(`#mark=${glucose.id}`) &&
    await page.evaluate(() => CSS.highlights.has("study-companion-focus") && [...CSS.highlights.get("study-companion-focus")][0]?.toString() === "glucose into ATP"), page.url());
  // A mark made since (here sent as from the PC, with no heading found): counted, then added.
  const nucleus = await api(`/api/study/sessions/${pdfSession.id}/marks`, { method: "POST", body: JSON.stringify({ kind: "text", quote: "The nucleus keeps the DNA", color: "yellow", anchor: { prefix: "", suffix: "." } }) });
  await page.goto(`${SERVER}/study?session=${pdfSession.id}`, { waitUntil: "load" });
  await page.waitForFunction(() => document.querySelector("#make-map").textContent === "Update map (1 new)", { timeout: 8000 }).catch(() => {});
  check("map: a new mark is counted on the button", (await page.$eval("#make-map", (b) => b.textContent)) === "Update map (1 new)", await page.$eval("#make-map", (b) => b.textContent));
  await page.tap("#make-map");
  await page.waitForFunction(() => document.querySelector("#make-map").textContent === "Update map" && document.querySelector("#map-status").hidden, { timeout: 15000, polling: 200 }).catch(() => {});
  const updated = await mapOf();
  check("map: after Update the earlier keywords are unchanged, the new mark under Other marks",
    JSON.stringify(updated.slice(0, 2).map((b) => [b.label, b.children.map((c) => c.label)])) === JSON.stringify(map.map((b) => [b.label, b.children.map((c) => c.label)])) &&
    updated[2]?.label === "Other marks" && updated[2].children[0]?.id === nucleus.id, JSON.stringify(updated));
  // Deleting a mark in the list takes it off the map.
  page.once("dialog", (d) => d.accept());
  await page.evaluate((quote) => [...document.querySelectorAll("#marks-list li")].find((li) => li.querySelector(".quote").textContent === quote).querySelector("button.delete").click(), "Ribosomes read messenger RNA");
  await page.waitForFunction((id) => !document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`), { timeout: 8000 }, ribosomes.id).catch(() => {});
  map = await mapOf();
  check("map: a mark deleted in the list leaves the map", !map.some((b) => b.children.some((c) => c.id === ribosomes.id)) && !map.some((b) => b.label === "page two"), JSON.stringify(map.map((b) => b.label)));
  // A session with no marks: the hint, and the map from the conversation offered.
  await page.goto(`${SERVER}/study?session=${plainSession.id}`, { waitUntil: "load" });
  await page.waitForFunction(() => document.querySelector("#copy-info").textContent.length > 0);
  await sleep(300);
  const before = requests.length;
  await page.tap("#make-map");
  await sleep(400);
  const hint = await page.evaluate(() => ({ hint: document.querySelector("#map-hint").hidden ? "" : document.querySelector("#map-hint p").textContent, draft: document.querySelector("#map-draft").getBoundingClientRect().height }));
  check("map: with no marks, a hint and the map from the conversation offered", hint.hint.startsWith("Mark passages first: open the saved copy") && hint.draft >= 44, JSON.stringify(hint));
  check("map: …and nothing sent", !requests.slice(before).some((r) => r.url.includes("/map")));
  await page.screenshot({ path: `${OUT}/map-hint.png` });

  // A big map: 12 headings of 15 passages, a passage of 5000 characters, markup in the
  // text. Readable in both orientations: a list that folds, nothing wider than the screen.
  const bigSession = (await api("/api/study/sessions")).find((s) => s.url === "upload:big-course.pdf");
  const longMark = (await textMarks(bigSession.id)).find((m) => m.quote.startsWith("Unbroken"));
  await page.goto(`${SERVER}/study?session=${bigSession.id}`, { waitUntil: "load" });
  await page.waitForSelector("#marks-list li");
  await page.evaluate(() => { globalThis.__alerts = 0; globalThis.alert = () => { globalThis.__alerts += 1; }; });
  await page.tap("#make-map");
  await page.waitForFunction(() => document.querySelector("#map-outline .mm-mark") && document.querySelector("#map-status").hidden, { timeout: 30000, polling: 300 }).catch(() => {});
  const bigInfo = () => page.evaluate(() => {
    const branches = [...document.querySelectorAll("#map-outline details.mm-branch")];
    const shown = [...document.querySelectorAll("#map-outline summary, #map-outline .mm-mark")].filter((e) => e.getClientRects().length);
    return {
      branches: branches.length, open: branches.filter((d) => d.open).length,
      children: document.querySelectorAll("#map-outline .mm-mark").length,
      last: branches.at(-1)?.querySelector("summary strong").textContent,
      markup: branches[11]?.querySelector(".mm-heading").textContent,
      foreign: document.querySelectorAll("#map-box img, #map-box script, #map-box b, #map-box i").length,
      alerts: globalThis.__alerts,
      smallest: Math.min(...shown.map((e) => e.getBoundingClientRect().height)),
      wide: document.documentElement.scrollWidth - innerWidth,
    };
  });
  for (const [name, device] of [["portrait", PORTRAIT], ["landscape", LANDSCAPE]]) {
    await page.emulate(device);
    await sleep(400);
    const info = await bigInfo();
    check(`big map (${name}): 12 headings and Other marks, folded but the first three, 44 px to tap, nothing wider than the screen`,
      info.branches === 13 && info.open === 3 && info.children === 182 && info.last === "Other marks" && info.smallest >= 44 && info.wide <= 0, JSON.stringify(info));
    check(`big map (${name}): markup is shown as text, never run`, info.markup === "<b>Bold</b> & <script>alert(2)</script>: markup in a heading" && info.foreign === 0 && info.alerts === 0, JSON.stringify(info));
    await page.screenshot({ path: `${OUT}/map-big-${name}.png` });
  }
  await page.emulate(PORTRAIT);
  await sleep(300);
  await page.tap("#map-outline > ol > li:nth-child(5) summary");
  await sleep(200);
  check("big map: tapping a folded heading opens it", await page.$eval("#map-outline > ol > li:nth-child(5) details", (d) => d.open));
  await page.tap(`#map-outline .mm-mark[data-mark-id="${longMark.id}"]`);
  await sleep(300);
  const longOpen = await page.$eval(`#map-outline .mm-mark[data-mark-id="${longMark.id}"]`, (b) => {
    const more = b.nextElementSibling;
    const quote = more.querySelector("blockquote").getBoundingClientRect();
    return { shown: !more.hidden, length: more.querySelector("blockquote").textContent.length, right: Math.round(quote.right), width: innerWidth,
      wide: document.documentElement.scrollWidth - innerWidth, label: b.textContent.length, nocopy: more.querySelector(".mm-nocopy")?.textContent };
  });
  check("big map: a 5000-character passage opens in full, wrapped to the screen", longOpen.shown && longOpen.length === 4998 && longOpen.right <= longOpen.width && longOpen.wide <= 0 && longOpen.label <= 41, JSON.stringify(longOpen));
  check("big map: with no copy to go to, the passage says so", longOpen.nocopy === "No saved copy to show it in.", JSON.stringify(longOpen));
  await page.screenshot({ path: `${OUT}/map-big-open.png` });
}

// ---------- a stroke drawn on the live page, on the PC ----------
// The session made on the PC gets a saved copy (printed there: here the notes PDF), a
// circle drawn on the live page round "Ribosomes", and a stroke with only its place on the
// page. The copy shows the circle round the same word; the other is only listed.
{
  const put = await fetch(`${SERVER}/api/study/sessions/${plainSession.id}/copy?kind=print`, {
    method: "PUT", headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/pdf" }, body: readFileSync(`${PAGES}/notes.pdf`),
  });
  check("the PC's session gets a printed copy", put.ok && (await put.json()).copy?.kind === "print");
}
const circle = [];
for (let i = 0; i <= 24; i += 1) circle.push(Math.round((52 + 52 * Math.cos((i / 24) * 2 * Math.PI)) * 10) / 10, Math.round((12 + 12 * Math.sin((i / 24) * 2 * Math.PI)) * 10) / 10, 0.5);
const fromPage = await api(`/api/study/sessions/${plainSession.id}/marks`, { method: "POST", body: JSON.stringify({
  kind: "ink", quote: "Ribosomes read messenger RNA", color: "red",
  anchor: { surface: "page", width: 2.5, points: circle, doc: { x: 300, y: 2000, vw: 1200 },
    text: { exact: "Ribosomes", at: 0, prefix: "", suffix: " read messenger RNA", dx: -6, dy: -5, h: 16 } },
}) });
const placeOnly = await api(`/api/study/sessions/${plainSession.id}/marks`, { method: "POST", body: JSON.stringify({
  kind: "ink", quote: "", color: "blue", anchor: { surface: "page", width: 2.5, points: [0, 0, 0.5, 40, 10, 0.5], doc: { x: 50, y: 80, vw: 1200 } },
}) });
check("strokes of the live page are kept", fromPage?.anchor?.surface === "page" && fromPage.anchor.text?.exact === "Ribosomes" && placeOnly?.anchor?.surface === "page", JSON.stringify([fromPage?.anchor?.text, placeOnly?.id]));
await page.goto(`${SERVER}/study?session=${plainSession.id}`, { waitUntil: "load" });
await page.waitForSelector("#ink-list li");
{
  const item = await page.$eval("#ink-list li", (li) => ({ text: li.textContent, show: li.querySelector("a.button")?.getAttribute("href") || "" }));
  check("the study page lists the live page's drawing, saying where it was made", item.text.includes("Drawing on the page · 2 strokes") && item.text.includes("Also on the copy, by its text.") &&
    item.show.endsWith(`#ink=${fromPage.id},${placeOnly.id}`), JSON.stringify(item));
  await page.screenshot({ path: `${OUT}/session-page-drawing.png`, fullPage: true });
  await Promise.all([page.waitForNavigation({ waitUntil: "load" }), page.tap("#ink-list li a.button")]);
}
await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
await page.waitForFunction((id) => globalThis.__studyCompanionInk?.state().strokes.some((s) => s.id === id), { timeout: 10000 }, fromPage.id).catch(() => {});
await sleep(1500); // Show scrolls to it
{
  const state = await page.evaluate(() => globalThis.__studyCompanionInk.state());
  const st = state.strokes.find((x) => x.id === fromPage.id);
  const char = await page.evaluate(() => {
    for (const span of document.querySelectorAll(".textLayer span")) {
      const node = span.firstChild;
      const at = node?.nodeType === 3 ? node.data.indexOf("Ribosomes read") : -1;
      if (at < 0) continue;
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + 1);
      const b = range.getBoundingClientRect();
      return { left: b.left + scrollX, top: b.top + scrollY, height: b.height, inView: b.top >= 0 && b.bottom <= innerHeight };
    }
    return null;
  });
  const s = char ? char.height / 16 : 0;
  check("the copy shows the stroke of the live page next to its text", Boolean(st && char) && st.surface === "page" && !st.hidden &&
    Math.abs(st.s - s) < 0.01 && Math.abs(st.x - (char.left - 6 * s)) < 1.5 && Math.abs(st.y - (char.top - 5 * s)) < 1.5, JSON.stringify({ st, char, s }));
  check("…and Show went to it", Boolean(char?.inView), JSON.stringify(char));
  check("a stroke of the live page with no text is not drawn on the copy", !state.strokes.some((x) => x.id === placeOnly.id && !x.hidden) && state.unsaved === 0 && state.saving === 0,
    JSON.stringify(state.strokes));
  await page.screenshot({ path: `${OUT}/viewer-page-drawing.png` });
}
check("showing them saved nothing", (await inkMarks(plainSession.id)).length === 2);

// ---------- studying a PDF from the iPad ----------
await page.goto(`${SERVER}/study`, { waitUntil: "load" });
await page.waitForSelector("#sessions a.session");
let input = await page.$("#pdf-file");
await input.uploadFile("/tmp/fake.pdf");
await page.waitForFunction(() => !document.querySelector("#notice").hidden, { timeout: 10000 }).catch(() => {});
check("a file that is not a PDF is refused", await page.$eval("#notice", (p) => p.textContent) === "This file is not a PDF.");
input = await page.$("#pdf-file");
await input.uploadFile("/tmp/scanned.pdf");
await page.waitForFunction(() => /no text/.test(document.querySelector("#notice").textContent), { timeout: 15000 }).catch(() => {});
check("a PDF with no text is refused", await page.$eval("#notice", (p) => p.textContent) === "This PDF has no text to read: it may be scanned pages.");
const count = (await api("/api/study/sessions")).length;
input = await page.$("#pdf-file");
const progressSeen = page.waitForFunction(() => /Reading page|Sending|Starting|Opening/.test(document.querySelector("#upload-text").textContent), { timeout: 15000, polling: 10 }).then(() => true, () => false);
await Promise.all([page.waitForNavigation({ waitUntil: "load", timeout: 30000 }), input.uploadFile(`${PAGES}/notes.pdf`)]);
check("the upload shows its progress", await progressSeen);
const after = await api("/api/study/sessions");
const made = after.find((s) => !sessions.some((old) => old.id === s.id) && s.url === "upload:notes.pdf");
check("an uploaded PDF makes a session with the PDF as its copy", after.length === count + 1 && made?.copy?.kind === "pdf", JSON.stringify(made));
check("and opens it", page.url() === `${SERVER}/study?session=${made?.id}`, page.url());
await page.waitForFunction(() => !document.querySelector("#open-copy").hidden, { timeout: 10000 }).catch(() => {});
check("with Open the PDF", await page.$eval("#open-copy", (a) => !a.hidden && a.textContent === "Open the PDF"));
check("titled from the PDF", await page.$eval("#heading", (h) => h.textContent) === "Cell biology notes");

// ---------- touch-sized controls, both ways round ----------
async function smallTargets() {
  return page.evaluate(() => [...document.querySelectorAll("button, a.button, label.button, .tools button, #back, a.session")]
    .filter((e) => e.offsetParent !== null || getComputedStyle(e).position === "fixed")
    .map((e) => ({ e, r: e.getBoundingClientRect() }))
    .filter(({ r }) => r.width > 0 && (r.width < 44 || r.height < 44))
    .map(({ e, r }) => `${e.id || e.className || e.textContent.trim()} ${Math.round(r.width)}x${Math.round(r.height)}`));
}
async function cdpNodes(hostName) {
  const { root } = await cdp.send("DOM.getDocument", { depth: -1, pierce: true });
  const out = [];
  const walk = (node, inHost) => {
    const here = inHost || node.nodeName.toLowerCase() === hostName;
    if (here && node.nodeType === 1) {
      const attrs = node.attributes || [];
      const cls = attrs[attrs.indexOf("class") + 1] || "";
      const text = (node.children || []).filter((c) => c.nodeType === 3).map((c) => c.nodeValue).join("");
      out.push({ id: node.backendNodeId, nodeName: node.nodeName, attributes: cls.split(/\s+/), text, hidden: attrs.includes("hidden") });
    }
    for (const child of [...(node.children || []), ...(node.shadowRoots || [])]) walk(child, here);
  };
  walk(root, false);
  return out;
}
async function boxOf(backendNodeId) {
  try {
    const { model } = await cdp.send("DOM.getBoxModel", { backendNodeId });
    const [x1, y1, x2, , , y3] = model.border;
    return { x: x1, y: y1, w: x2 - x1, h: y3 - y1 };
  } catch {
    return null; // not rendered
  }
}
async function cdpBox(hostName, test) {
  for (const node of await cdpNodes(hostName)) {
    if (!test(node)) continue;
    const box = await boxOf(node.id);
    if (box && box.w > 0) return box;
  }
  return null;
}
async function cdpCount(hostName, test) {
  let n = 0;
  for (const node of await cdpNodes(hostName)) if (test(node) && (await boxOf(node.id))?.w > 0) n += 1;
  return n;
}
async function smallShadowButtons(hostName) {
  const small = [];
  for (const node of await cdpNodes(hostName)) {
    if (node.nodeName !== "BUTTON" || node.attributes.includes("note-tag")) continue;
    const box = await boxOf(node.id);
    if (box && box.w > 0 && (box.w < 43.5 || box.h < 43.5)) small.push(`${node.attributes.join(".")}${node.text} ${Math.round(box.w)}x${Math.round(box.h)}`);
  }
  return small;
}
async function noSideScroll() {
  return page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
}

for (const [name, device] of [["portrait", PORTRAIT], ["landscape", LANDSCAPE]]) {
  await page.emulate(device);
  await page.goto(`${SERVER}/study`, { waitUntil: "load" });
  await page.waitForSelector("#sessions a.session");
  await sleep(300);
  check(`${name}: the list has no sideways scroll`, await noSideScroll());
  check(`${name}: list controls are at least 44 px`, (await smallTargets()).length === 0, JSON.stringify(await smallTargets()));
  await page.screenshot({ path: `${OUT}/list-${name}.png` });
  await page.goto(`${SERVER}/study?session=${pdfSession.id}`, { waitUntil: "load" });
  await page.waitForSelector("#marks-list li");
  await sleep(300);
  check(`${name}: the session has no sideways scroll`, await noSideScroll());
  check(`${name}: session controls are at least 44 px`, (await smallTargets()).length === 0, JSON.stringify(await smallTargets()));
  await page.screenshot({ path: `${OUT}/session-${name}.png` });
  await page.screenshot({ path: `${OUT}/session-${name}-full.png`, fullPage: true });
  await page.goto(viewerUrl, { waitUntil: "load" });
  await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
  await sleep(500);
  check(`${name}: the copy has no sideways scroll`, await noSideScroll(), await page.evaluate(() => `${document.documentElement.scrollWidth} > ${document.documentElement.clientWidth}`));
  check(`${name}: viewer controls are at least 44 px`, (await smallTargets()).length === 0, JSON.stringify(await smallTargets()));
  await page.evaluate(() => globalThis.__studyCompanionInk.setMode(true));
  await sleep(200);
  const smallInk = await smallShadowButtons("study-companion-ink");
  check(`${name}: the pen bar's buttons are at least 44 px`, smallInk.length === 0, JSON.stringify(smallInk));
  await page.screenshot({ path: `${OUT}/viewer-${name}-drawing.png` });
  await page.evaluate(() => globalThis.__studyCompanionInk.setMode(false));
  await selectText("They turn glucose");
  await sleep(900);
  const smallMark = await smallShadowButtons("study-companion-marker");
  const markBar = await markerBox();
  check(`${name}: the Mark bar's buttons are at least 44 px`, Boolean(markBar) && smallMark.length === 0, JSON.stringify(smallMark));
  await page.screenshot({ path: `${OUT}/viewer-${name}.png` });
}

// Turning the iPad: the pages fit the new width.
await page.emulate(LANDSCAPE);
await page.goto(viewerUrl, { waitUntil: "load" });
await page.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 20000 });
const wide = await page.$eval(".page", (p) => p.getBoundingClientRect().width);
await page.setViewport(PORTRAIT.viewport);
await cdp.send("Emulation.setDeviceMetricsOverride", { width: 834, height: 1194, deviceScaleFactor: 2, mobile: true, screenOrientation: { type: "portraitPrimary", angle: 0 } });
await sleep(800);
const narrow = await page.$eval(".page", (p) => p.getBoundingClientRect().width);
check("turned to portrait, the pages fit again", narrow < wide && (await noSideScroll()), `${Math.round(wide)} -> ${Math.round(narrow)}`);
await cdp.send("Emulation.clearDeviceMetricsOverride");

// ---------- nothing went wrong on the way ----------
check("no page or console errors", errors.length === 0, errors.join(" | "));
check("nothing blocked by the Content-Security-Policy", violations.length === 0, violations.join(" | "));
check("no request left the mini PC", outside.length === 0, outside.join(" "));

await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
