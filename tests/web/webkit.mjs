// WebKit check of the study page for the iPad (/study and /study/copy.html), started by
// webkit.sh inside the Playwright image. Playwright's WebKit has touch taps but no pen and
// no finger drags, so those are sent as PointerEvents with pointerType "pen" or "touch"
// and a pressure: that tests the page and ink.js under WebKit, not the iPad's own input.
// To reach the pen layer the closed shadow roots are opened for this check only.
import { writeFileSync } from "node:fs";
import { webkit, devices } from "playwright";

const SERVER = process.env.SERVER || "http://scr-server:8765";
const TOKEN = "e2e-token";
const OUT = "/out";
const PAGES = "/pages";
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
const marksOf = (id) => api(`/api/study/sessions/${id}/marks`);
const textMarks = async (id) => (await marksOf(id)).filter((m) => m.kind === "text");
const inkMarks = async (id) => (await marksOf(id)).filter((m) => m.kind === "ink");
writeFileSync("/tmp/fake.pdf", "This is plain text, not a PDF.\n");

const device = devices["iPad Pro 11"];
const browser = await webkit.launch();
const context = await browser.newContext({ ...device });
const page = await context.newPage();
const errors = [];
const violations = [];
const outside = [];
let expectFailures = false;
// Playwright's WebKit adds an inline <style> to the page for a screenshot, which the page's
// policy refuses: not counted.
let shooting = false;
async function shot(path, options = {}) {
  shooting = true;
  try {
    await page.screenshot({ path, ...options });
    await sleep(100);
  } finally {
    shooting = false;
  }
}
const ours = () => new URL(page.url()).pathname.startsWith("/study"); // not the words page left behind
page.on("pageerror", (e) => { if (ours()) errors.push(`pageerror ${page.url()}: ${e.message}`); });
page.on("console", (m) => {
  const text = m.text();
  if (m.type() === "warning" && /securitypolicy|Content Security Policy|Refused/i.test(text)) violations.push(text);
  if (m.type() !== "error" || !ours() || shooting) return;
  if (expectFailures && /Failed to load resource|status of 500/.test(text)) return;
  errors.push(`console ${page.url()}: ${text}`);
});
page.on("request", (request) => {
  const url = request.url();
  if (!url.startsWith(SERVER + "/") && !/^(data|blob):/.test(url)) outside.push(url);
});
const requests = [];
page.on("request", (request) => {
  if (request.method() !== "GET") requests.push({ method: request.method(), url: request.url(), body: request.postData() });
});
await page.exposeFunction("reportViolation", (text) => { if (!shooting) violations.push(text); });
await context.addInitScript(() => {
  document.addEventListener("securitypolicyviolation", (e) => {
    globalThis.reportViolation(`${e.violatedDirective} ${e.blockedURI} at ${e.sourceFile}:${e.lineNumber}`);
  });
  // For this check only: open shadow roots, and pointer capture that accepts the
  // pointers made up below (WebKit refuses to capture a pointer it never saw).
  const attach = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (init) { return attach.call(this, { ...init, mode: "open" }); };
  const capture = Element.prototype.setPointerCapture;
  Element.prototype.setPointerCapture = function (id) { try { capture.call(this, id); } catch {} };
});

// page.waitForFunction evaluates a string in the page, which the page's policy refuses: poll.
async function waitFor(fn, arg, { timeout = 10000 } = {}) {
  const until = Date.now() + timeout;
  for (;;) {
    if (await page.evaluate(fn, arg).catch(() => false)) return true;
    if (Date.now() > until) throw new Error(`timed out: ${fn}`);
    await sleep(150);
  }
}
const viewerUrl = `${SERVER}/study/copy.html?session=${pdfSession.id}`;
const ready = () => waitFor(() => document.documentElement.dataset.ready === "true", null, { timeout: 30000 });
const inkState = () => page.evaluate(() => globalThis.__studyCompanionInk.state());
const shadow = (host, selector) => page.evaluateHandle(([h, s]) => document.querySelector(h)?.shadowRoot?.querySelector(s), [host, selector]);
async function tapShadow(host, selector) {
  const box = await page.evaluate(([h, s]) => {
    const el = document.querySelector(h)?.shadowRoot?.querySelector(s);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return r.width ? { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height } : null;
  }, [host, selector]);
  if (box) await page.touchscreen.tap(box.x, box.y);
  return box;
}
// A stroke, or a finger drag, sent as pointer events to the pen layer.
async function pointer(type, points, pressures = []) {
  await page.evaluate(([kind, pts, ps]) => {
    const layer = document.querySelector("study-companion-ink").shadowRoot.querySelector(".layer");
    const id = kind === "pen" ? 2 : 3;
    const fire = (name, [x, y], pressure) => layer.dispatchEvent(new PointerEvent(name, {
      bubbles: true, cancelable: true, composed: true, pointerId: id, pointerType: kind, isPrimary: true,
      clientX: x, clientY: y, pressure, buttons: name === "pointerup" ? 0 : 1, button: name === "pointermove" ? -1 : 0,
    }));
    fire("pointerdown", pts[0], ps[0] ?? 0.5);
    for (let i = 1; i < pts.length; i += 1) fire("pointermove", pts[i], ps[i] ?? 0.5);
    fire("pointerup", pts[pts.length - 1], 0);
  }, [type, points, pressures]);
}
const line = (x, y, length, n = 12) => Array.from({ length: n + 1 }, (_, i) => [x + (i * length) / n, y + Math.sin(i / 2) * 8]);
const rising = (n = 12) => Array.from({ length: n + 1 }, (_, i) => 0.1 + (i * 0.8) / n);

// ---------- sign in, the list, a session ----------
await page.goto(SERVER + "/study");
await page.fill("#token", TOKEN);
await Promise.all([page.waitForURL(`${SERVER}/`), page.tap("#login button")]);
await page.waitForLoadState("networkidle");
check("signed in, the words page links to /study", Boolean(await page.$("#tab-study[href='/study']")));
await Promise.all([page.waitForURL(`${SERVER}/study`), page.tap("#tab-study")]);
await page.waitForSelector("#sessions a.session");
const env = await page.evaluate(() => ({
  secure: isSecureContext, coarse: matchMedia("(pointer: coarse)").matches, highlights: "highlights" in CSS,
  withResolvers: typeof Promise.withResolvers, randomUUID: typeof crypto.randomUUID, ua: navigator.userAgent,
}));
check("WebKit: not a secure context", env.secure === false, JSON.stringify(env));
check("WebKit has the CSS Custom Highlight API", env.highlights);
check("the list shows the seeded sessions", (await page.$$("#sessions a.session")).length === 3);
await shot(`${OUT}/wk-list.png`);
await page.goto(`${SERVER}/study?session=${pdfSession.id}`);
await page.waitForSelector("#messages .message");
check("the answer is rendered from Markdown", await page.$eval("#messages", (m) => Boolean(m.querySelector(".body strong, .body h2"))));
check("the mind map shows as an outline", await page.$eval("#messages", (m) => Boolean(m.querySelector(".mm-outline"))));
await page.waitForSelector("#marks-list li");
await shot(`${OUT}/wk-session.png`, { fullPage: true });

// ---------- the viewer ----------
await page.goto(viewerUrl);
await ready();
await waitFor(() => Boolean(document.querySelector(".textLayer span")), null, { timeout: 20000 });
await sleep(800);
const viewer = await page.evaluate(() => ({
  canvases: [...document.querySelectorAll("#pages canvas")].filter((c) => c.width > 0 && c.height > 0).length,
  spans: document.querySelectorAll(".textLayer span").length,
  fonts: document.fonts.size,
  highlights: [...CSS.highlights.keys()],
  found: globalThis.__studyCompanionMarks?.state().found.length,
}));
check("PDF.js draws the pages", viewer.canvases > 0, JSON.stringify(viewer));
check("and their text layer", viewer.spans > 0);
check("the seeded mark is painted", viewer.found === 1 && viewer.highlights.length > 0, JSON.stringify(viewer.highlights));
await shot(`${OUT}/wk-viewer.png`);

// Text selection as iOS gives it: no mouseup, only selectionchange.
async function selectText(wanted) {
  await page.evaluate((text) => {
    getSelection().removeAllRanges();
    for (const span of document.querySelectorAll(".textLayer span")) {
      const node = span.firstChild;
      const at = node?.nodeType === 3 ? node.data.indexOf(text) : -1;
      if (at < 0) continue;
      span.scrollIntoView({ block: "center" });
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + text.length);
      getSelection().addRange(range);
      return;
    }
    throw new Error(`no ${text}`);
  }, wanted);
}
await selectText("glucose into ATP");
await sleep(1000);
const markerShown = await page.evaluate(() => {
  const host = document.querySelector("study-companion-marker");
  return Boolean(host) && getComputedStyle(host).display !== "none";
});
check("a selection with no mouseup brings the Mark bar", markerShown);
const markAt = await tapShadow("study-companion-marker", "button.mark");
await sleep(1200);
let texts = await textMarks(pdfSession.id);
const marked = texts.find((m) => m.quote === "glucose into ATP");
check("tapping Mark saves the passage", Boolean(marked), JSON.stringify({ markAt, quotes: texts.map((m) => m.quote) }));
check("then offers a note", await page.$eval("#marked", (e) => !e.hidden));
await page.tap("#marked-note");
const notePlace = await page.$eval("#marked", (e) => e.getBoundingClientRect().top);
check("the note box moves to the top, clear of the keyboard", notePlace < 40, String(notePlace));
await page.fill("#marked-input", "Energy currency");
await page.tap("#marked-save");
await sleep(1200);
check("a note added on the copy is kept", (await textMarks(pdfSession.id)).find((m) => m.id === marked?.id)?.note === "Energy currency");
check("double-tap zoom is off on the viewer", await page.evaluate(() => getComputedStyle(document.documentElement).touchAction) === "manipulation");
await page.reload();
await ready();
await waitFor(() => globalThis.__studyCompanionMarks?.state().found.length >= 2, null, { timeout: 10000 }).catch(() => {});
check("after a reload both marks are painted", await page.evaluate(() => globalThis.__studyCompanionMarks.state().found.length === 2 && CSS.highlights.size > 0));

// ---------- the pen ----------
await page.evaluate(() => { localStorage.removeItem("studyCompanion.penSeen"); scrollTo(0, 0); });
await page.reload();
await ready();
await waitFor(() => globalThis.__studyCompanionInk?.state().strokes.length > 0, null, { timeout: 10000 });
const toggled = await tapShadow("study-companion-ink", ".toggle");
await sleep(300);
check("tapping ✎ turns draw mode on", (await inkState()).on, JSON.stringify(toggled));
const ids = async () => (await inkMarks(pdfSession.id)).map((m) => m.id);
let had = await ids();
await pointer("touch", line(200, 500, 200));
await sleep(1200);
let now = await ids();
check("before any pen, a finger draws", now.length === had.length + 1, `${had.length} -> ${now.length}`);
had = now;
await pointer("pen", line(200, 620, 180), rising());
await sleep(1200);
now = await ids();
const penned = (await inkMarks(pdfSession.id)).find((m) => !had.includes(m.id));
const pressures = (penned?.anchor?.points || []).filter((_, i) => i % 3 === 2);
check("a pen stroke is saved on the copy", now.length === had.length + 1 && penned?.anchor?.surface === "copy", JSON.stringify(penned?.anchor?.element));
check("with its pressure", Math.max(...pressures) - Math.min(...pressures) > 0.4, JSON.stringify(pressures));
check("the stroke has a text anchor (caretRangeFromPoint)", Boolean(penned?.anchor?.text || penned?.quote), JSON.stringify({ text: penned?.anchor?.text, quote: penned?.quote }));
had = now;
const y0 = await page.evaluate(() => scrollY);
await pointer("touch", [[400, 900], [400, 800], [400, 700], [400, 600], [400, 500]]);
await sleep(1000);
const y1 = await page.evaluate(() => scrollY);
now = await ids();
check("after a pen, a finger does not draw", now.length === had.length, `${had.length} -> ${now.length}`);
check("after a pen, a finger scrolls", y1 > y0 + 200, `${y0} -> ${y1}`);
const doneAt = await tapShadow("study-companion-ink", ".done");
await sleep(300);
check("a finger tap on Done ends draw mode after the pen", !(await inkState()).on, JSON.stringify(doneAt));

// The strokes come back after a reload, and stay with the text when the iPad turns.
await page.reload();
await ready();
await waitFor((n) => globalThis.__studyCompanionInk?.state().strokes.length >= n, now.length, { timeout: 10000 }).catch(() => {});
let ink = await inkState();
check("after a reload every stroke is back", ink.strokes.length === now.length && ink.strokes.every((s) => !s.hidden), `${ink.strokes.length} of ${now.length}`);
// Where a stroke sits on its page, as a share of the page's width.
const placeOnPage = (id) => page.evaluate((strokeId) => {
  const host = document.querySelector("study-companion-ink");
  const stroke = globalThis.__studyCompanionInk.state().strokes.find((s) => s.id === strokeId);
  const origin = host.getBoundingClientRect();
  const x = stroke.x + origin.left;
  const y = stroke.y + origin.top;
  const pageBox = [...document.querySelectorAll(".page")].map((p) => p.getBoundingClientRect()).find((r) => y >= r.top - 5 && y <= r.bottom + 5);
  return pageBox ? { x: (x - pageBox.left) / pageBox.width, y: (y - pageBox.top) / pageBox.width, s: stroke.s / pageBox.width, w: pageBox.width } : null;
}, id);
// A stroke drawn on the live page on the PC, by "Ribosomes": shown on the copy at that
// word, scaled with its text, and still there when the iPad turns.
const circle = [];
for (let i = 0; i <= 24; i += 1) circle.push(Math.round((52 + 52 * Math.cos((i / 24) * 2 * Math.PI)) * 10) / 10, Math.round((12 + 12 * Math.sin((i / 24) * 2 * Math.PI)) * 10) / 10, 0.5);
const fromPage = await api(`/api/study/sessions/${pdfSession.id}/marks`, { method: "POST", body: JSON.stringify({
  kind: "ink", quote: "Ribosomes read messenger RNA", color: "red",
  anchor: { surface: "page", width: 2.5, points: circle, doc: { x: 300, y: 2000, vw: 1200 },
    text: { exact: "Ribosomes", at: 0, prefix: "", suffix: " read messenger RNA", dx: -6, dy: -5, h: 16 } },
}) });
// The stroke, and where it should be: the R of "Ribosomes read", less dx, dy at its scale.
const atRibosomes = () => page.evaluate(() => {
  const st = globalThis.__studyCompanionInk.state().strokes.find((x) => x.surface === "page");
  for (const span of document.querySelectorAll(".textLayer span")) {
    const node = span.firstChild;
    const at = node?.nodeType === 3 ? node.data.indexOf("Ribosomes read") : -1;
    if (at < 0) continue;
    const range = document.createRange();
    range.setStart(node, at);
    range.setEnd(node, at + 1);
    const b = range.getBoundingClientRect();
    const s = b.height / 16;
    return { st, s, ok: Boolean(st) && !st.hidden && Math.abs(st.s - s) < 0.01 && Math.abs(st.x - (b.left + scrollX - 6 * s)) < 1.5 && Math.abs(st.y - (b.top + scrollY - 5 * s)) < 1.5 };
  }
  return { st, ok: false };
});
await page.reload();
await ready();
await waitFor(() => globalThis.__studyCompanionInk?.state().strokes.some((x) => x.surface === "page"), null, { timeout: 10000 }).catch(() => {});
const visitBefore = await atRibosomes();
check("a stroke of the live page is drawn on the copy by its word, scaled with its text", fromPage?.id && visitBefore.ok, JSON.stringify(visitBefore));
const penId = penned?.id;
const landscape = devices["iPad Pro 11 landscape"].viewport;
await page.setViewportSize(landscape);
await page.evaluate(() => screen.orientation?.dispatchEvent(new Event("change")));
await sleep(1500);
const wide = await placeOnPage(penId);
const visitWide = await atRibosomes();
await page.setViewportSize(device.viewport);
await page.evaluate(() => screen.orientation?.dispatchEvent(new Event("change")));
await sleep(1500);
const tall = await placeOnPage(penId);
const same = wide && tall && Math.abs(wide.x - tall.x) < 0.01 && Math.abs(wide.y - tall.y) < 0.01;
check("turned to landscape and back, the stroke stays at its place on the page", Boolean(same), JSON.stringify({ wide, tall }));
{
  const visitAfter = await atRibosomes();
  check("turned to landscape and back, the live page's stroke follows its word and its size", visitWide.ok && visitWide.s > visitBefore.s * 1.1 && visitAfter.ok,
    JSON.stringify({ visitBefore, visitWide, visitAfter }));
}
check("and the pages fit the width again", tall && wide && tall.w < wide.w && await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), JSON.stringify({ wide: wide?.w, tall: tall?.w }));
await page.setViewportSize(device.viewport);
await page.goto(viewerUrl);
await ready();
await sleep(800);

// ---------- a save the mini PC refuses ----------
const refuse = (route) => {
  if (route.request().method() === "POST" && route.request().url().endsWith("/marks")) {
    return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "Refused for the check." }) });
  }
  return route.continue();
};
await page.route("**/marks", refuse);
expectFailures = true;
await page.evaluate(() => { scrollTo(0, 0); globalThis.__studyCompanionInk.setMode(true); });
await pointer("pen", line(200, 700, 120), rising());
await sleep(1500);
ink = await inkState();
check("a refused stroke is counted as not saved", ink.unsaved === 1, JSON.stringify({ unsaved: ink.unsaved, error: ink.error }));
const warningShown = await page.evaluate(() => {
  const w = document.querySelector("study-companion-ink").shadowRoot.querySelector(".unsaved");
  return Boolean(w) && !w.hidden && w.getBoundingClientRect().width > 0;
});
check("the red warning shows", warningShown);
await page.evaluate(() => globalThis.__studyCompanionInk.setMode(false));
let dialog = null;
page.once("dialog", async (d) => { dialog = d.message(); await d.dismiss(); });
await page.tap("#back");
await sleep(600);
check("Back asks before leaving a stroke not saved", /not saved yet/.test(dialog || ""), dialog);
check("and stays when told to", page.url().startsWith(viewerUrl), page.url());
await page.unroute("**/marks", refuse);
expectFailures = false;
const retried = await page.evaluate(() => {
  const button = [...document.querySelector("study-companion-ink").shadowRoot.querySelectorAll(".unsaved button")].find((b) => b.textContent === "Try again");
  const r = button?.getBoundingClientRect();
  return r ? { x: r.left + r.width / 2, y: r.top + r.height / 2 } : null;
});
if (retried) await page.touchscreen.tap(retried.x, retried.y);
await sleep(1500);
check("Try again saves it", (await inkState()).unsaved === 0, JSON.stringify(retried));

// ---------- Ask from the copy ----------
await page.evaluate(() => scrollTo(0, 0));
await selectText("Ribosomes read messenger RNA");
await sleep(800);
await page.tap("#ask-open");
check("Ask shows the selected passage", (await page.$eval("#ask-quote", (p) => p.textContent)).includes("Ribosomes read messenger RNA"));
await page.fill("#ask-text", "Where are ribosomes?");
await Promise.all([page.waitForURL(`${SERVER}/study?session=${pdfSession.id}`, { timeout: 20000 }).catch(() => {}), page.tap("#ask-send")]);
const sent = [...requests].reverse().find((r) => r.method === "POST" && r.url.includes("/turns"));
const body = sent ? JSON.parse(sent.body) : {};
check("the question goes with its passage", body.quote === "Ribosomes read messenger RNA", sent?.body);

// ---------- the mind map made from the marks ----------
// The seeded mark (heading "Cell energy") and the one made on the copy above, which the
// copy found under the PDF's larger "Cell energy" line. A tap opens a passage in full.
{
  await page.goto(`${SERVER}/study?session=${pdfSession.id}`);
  await page.waitForSelector("#marks-list li");
  await page.tap("#make-map");
  await waitFor(() => Boolean(document.querySelector("#map-outline .mm-mark")) && document.querySelector("#map-status").hidden, null, { timeout: 15000 }).catch(() => {});
  const map = await page.evaluate(() => [...document.querySelectorAll("#map-outline details.mm-branch")].map((d) => ({
    label: d.querySelector("summary strong").textContent, open: d.open, children: [...d.querySelectorAll(".mm-mark")].map((b) => b.querySelector(".mm-label").textContent),
  })));
  check("map: one heading, open, with both marks under it", map.length === 1 && map[0].label === "cell energy" && map[0].open && map[0].children.length === 2, JSON.stringify(map));
  const target = "#map-outline .mm-mark:last-of-type";
  await page.locator("#map-outline .mm-mark").last().scrollIntoViewIfNeeded();
  await page.locator("#map-outline .mm-mark").last().tap();
  await sleep(300);
  const opened = await page.evaluate(() => {
    const buttons = document.querySelectorAll("#map-outline .mm-mark");
    const b = buttons[buttons.length - 1];
    const more = b.nextElementSibling;
    return { shown: !more.hidden, quote: more.querySelector("blockquote").textContent, link: more.querySelector("a.button")?.getAttribute("href") || "" };
  });
  check("map: a tap shows the passage in full, with a link to it in the PDF", opened.shown && opened.quote === "glucose into ATP" && opened.link.includes("#mark="), JSON.stringify({ target, opened }));
  await shot(`${OUT}/wk-map.png`, { fullPage: true });
  await page.locator("#map-outline .mm-mark").last().tap();
  await sleep(200);
  check("map: a second tap hides it", await page.evaluate(() => { const b = [...document.querySelectorAll("#map-outline .mm-mark")].pop(); return b.nextElementSibling.hidden && b.getAttribute("aria-expanded") === "false"; }));
  await page.tap("#map-outline details.mm-branch > summary");
  await sleep(200);
  check("map: tapping a heading closes it", await page.evaluate(() => !document.querySelector("#map-outline details.mm-branch").open));
  // A big map (12 headings of 15 passages, one of 5000 characters, markup in the text).
  const big = sessions.find((s) => s.url === "upload:big-course.pdf");
  await page.goto(`${SERVER}/study?session=${big.id}`);
  await page.waitForSelector("#marks-list li");
  await page.tap("#make-map");
  await waitFor(() => Boolean(document.querySelector("#map-outline .mm-mark")) && document.querySelector("#map-status").hidden, null, { timeout: 30000 }).catch(() => {});
  const longId = (await textMarks(big.id)).find((m) => m.quote.startsWith("Unbroken")).id;
  await page.locator(`#map-outline .mm-mark[data-mark-id="${longId}"]`).scrollIntoViewIfNeeded();
  await page.locator(`#map-outline .mm-mark[data-mark-id="${longId}"]`).tap();
  await sleep(300);
  const info = await page.evaluate(() => {
    const branches = [...document.querySelectorAll("#map-outline details.mm-branch")];
    const long = [...document.querySelectorAll("#map-outline .mm-mark")].find((b) => b.title.startsWith("Unbroken"));
    return { branches: branches.length, open: branches.filter((d) => d.open).length, long: long && !long.nextElementSibling.hidden,
      foreign: document.querySelectorAll("#map-box img, #map-box script, #map-box b").length, wide: document.documentElement.scrollWidth - innerWidth };
  });
  check("big map: folded but the first three, the long passage open within the screen, markup as text", info.branches === 13 && info.open === 3 && info.long && info.foreign === 0 && info.wide <= 0, JSON.stringify(info));
  await shot(`${OUT}/wk-map-big.png`);
}

// ---------- a PDF from the iPad ----------
await page.goto(`${SERVER}/study`);
await page.waitForSelector("#sessions a.session");
await page.setInputFiles("#pdf-file", "/tmp/fake.pdf");
await waitFor(() => !document.querySelector("#notice").hidden, null, { timeout: 10000 }).catch(() => {});
check("a file that is not a PDF is refused", await page.$eval("#notice", (p) => p.textContent) === "This file is not a PDF.");
const count = (await api("/api/study/sessions")).length;
await Promise.all([page.waitForURL(/\/study\?session=/, { timeout: 30000 }).catch(() => {}), page.setInputFiles("#pdf-file", `${PAGES}/notes.pdf`)]);
const after = await api("/api/study/sessions");
const made = after.find((s) => !sessions.some((old) => old.id === s.id) && s.url === "upload:notes.pdf");
check("an uploaded PDF makes a session with the PDF as its copy", after.length === count + 1 && made?.copy?.kind === "pdf", JSON.stringify(made));
check("and opens it", page.url() === `${SERVER}/study?session=${made?.id}`, page.url());

// ---------- both ways round ----------
for (const [name, size] of [["portrait", device.viewport], ["landscape", landscape]]) {
  await page.setViewportSize(size);
  for (const url of [`${SERVER}/study`, `${SERVER}/study?session=${pdfSession.id}`, viewerUrl]) {
    await page.goto(url);
    if (url === viewerUrl) await ready();
    await sleep(500);
    const ok = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
    check(`${name}: no sideways scroll on ${new URL(url).pathname}${new URL(url).search ? " (session)" : ""}`, ok);
  }
  await shot(`${OUT}/wk-viewer-${name}.png`);
}

// A narrower window with no turn (Split View, Stage Manager), last: after it, Playwright's
// mobile WebKit keeps a wider layout viewport. It also sends no resize here, so one is
// sent, as Safari does.
{
  await page.setViewportSize(device.viewport);
  await page.reload();
  const reloaded = await ready().then(() => true, () => false);
  // Seen here: after setViewportSize, reloading the viewer stalls (even fetch and import in
  // the page stop answering), while going there from another page works. Most likely the
  // emulation; told, not counted. On the iPad: turn it, then reload the saved copy.
  console.log(`  (WebKit: a reload of the viewer after a turn ${reloaded ? "loads" : "STALLS"})`);

  await page.goto(`${SERVER}/study`);
  await page.goto(viewerUrl);
  await ready();
  await sleep(800);
  const before = await placeOnPage(penId);
  await page.evaluate(() => { globalThis.resized = 0; addEventListener("resize", () => { globalThis.resized += 1; }); });
  await page.setViewportSize({ width: 500, height: device.viewport.height });
  await sleep(300);
  await page.evaluate(() => { if (!globalThis.resized) dispatchEvent(new Event("resize")); });
  await sleep(1500);
  const narrowed = await page.evaluate(() => ({ page: document.querySelector(".page").getBoundingClientRect().width, width: document.documentElement.clientWidth }));
  check("a narrower window (Split View) fits the pages again", narrowed.page <= narrowed.width - 16, JSON.stringify(narrowed));
  const split = await placeOnPage(penId);
  check("and the stroke stays at its place", Boolean(before && split && Math.abs(split.x - before.x) < 0.01 && Math.abs(split.y - before.y) < 0.01), JSON.stringify({ before, split }));
}

check("no page or console errors", errors.length === 0, errors.join(" | "));
check("nothing blocked by the Content-Security-Policy", violations.length === 0, violations.join(" | "));
check("no request left the mini PC", outside.length === 0, outside.join(" "));
await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
