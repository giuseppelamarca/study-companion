// Headless Chrome check of marks (extension/marks.js, background.js, the panel's list)
// against a throwaway server with seeded sessions. Started by run.sh, inside Docker.
import { readFileSync } from "node:fs";
import puppeteer from "puppeteer";

const EXT = "/ext";
const SERVER = "http://scm-server:8765";
const TOKEN = "e2e-token";
const BASE = "http://scm-pages:8000/";
const OUT = "/home/pptruser/out";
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
const article = sessions.find((s) => s.url.endsWith("article.html"));
const marksOf = (id) => api(`/api/study/sessions/${id}/marks`);

const browser = await puppeteer.launch({
  headless: true,
  protocolTimeout: 45000, // a stuck step fails with the name of what it waited for
  dumpio: false,
  args: ["--no-sandbox", `--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});
const errors = [];
browser.on("targetcreated", async (t) => {
  if (t.type() === "page") (await t.page())?.on("pageerror", (e) => errors.push(`${t.url()}: ${e.message}`));
});
const swTarget = await browser.waitForTarget((t) => t.type() === "service_worker" && t.url().endsWith("background.js"), { timeout: 20000 });
const extId = new URL(swTarget.url()).host;
const sw = await swTarget.worker();
await sw.evaluate((server, token) => chrome.storage.local.set({ config: { server, token } }), SERVER, TOKEN);
check("extension loaded", Boolean(extId), extId);
// The worker says which version it is: the panel and the page scripts refuse an older one.
{
  const hello = await sw.evaluate(() => ({ version: WORKER_VERSION, manifest: chrome.runtime.getManifest().version }));
  check("the worker carries the manifest's version", hello.version === hello.manifest, JSON.stringify(hello));
}

const painted = (page) => page.evaluate(() => {
  const out = {};
  for (const [name, hl] of CSS.highlights) out[name] = [...hl].map((r) => ({ text: r.toString(), at: r.startContainer.parentElement.closest("[id]")?.id }));
  return out;
});

// 1. Saved marks are painted on load, the right occurrence wins, a missing one is skipped.
const page = await browser.newPage();
page.on("console", (m) => { if (m.type() === "error") errors.push(`console: ${m.text()}`); });
await page.goto(BASE + "article.html", { waitUntil: "load" });
await page.waitForFunction(() => CSS.highlights.size > 0, { timeout: 10000 }).catch(() => {});
let hl = await painted(page);
check("seeded mark painted from a content script", hl["study-companion-green"]?.length === 1, JSON.stringify(hl));
check("prefix/suffix pick the 2nd 'the leaf' (#p2)", hl["study-companion-green"]?.[0]?.at === "p2", JSON.stringify(hl["study-companion-green"]));
check("missing mark not painted", !hl["study-companion-blue"]);
check("page DOM untouched inside <body>", await page.evaluate(() => !document.body.querySelector("study-companion-marker, mark, [data-study]")));

// 2. Select across two paragraphs, press Mark.
async function selectAndMark(p, startSel, startText, endSel, endText, clickDx = 30) {
  await p.evaluate((startSel, startText, endSel, endText) => {
    const find = (sel, text) => {
      const walker = document.createTreeWalker(document.querySelector(sel), NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) { const i = n.data.indexOf(text); if (i >= 0) return [n, i]; }
      throw new Error("not found " + text);
    };
    const [a, i] = find(startSel, startText);
    const [b, j] = find(endSel, endText);
    const range = document.createRange();
    range.setStart(a, i);
    range.setEnd(b, j + endText.length);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  }, startSel, startText, endSel, endText);
  await sleep(300);
  const rect = await p.evaluate(() => {
    const host = document.querySelector("study-companion-marker");
    if (!host || getComputedStyle(host).display === "none") return null;
    const r = host.getBoundingClientRect();
    // The host is 0x0 (fixed, transformed); its shadow bar sets the size.
    return { x: r.left, y: r.top, w: r.width, h: r.height };
  });
  return rect;
}
const before = (await marksOf(article.id)).length;
const bar = await selectAndMark(page, "#p3", "stomata", "#p4", "close to keep");
check("Mark bar appears next to the selection", Boolean(bar), JSON.stringify(bar));
await page.screenshot({ path: `${OUT}/bar.png` });
if (bar) await page.mouse.click(bar.x + 30, bar.y + bar.h / 2);
await sleep(1200);
let saved = await marksOf(article.id);
const made = saved.find((m) => m.quote.startsWith("stomata"));
check("mark saved to the session", saved.length === before + 1 && Boolean(made), JSON.stringify(made));
check("quote has a space between paragraphs", made?.quote === "stomata. They open by day. At night the pores close to keep", made?.quote);
check("anchor has prefix and suffix", made?.anchor?.prefix.endsWith("tiny pores called ") && made?.anchor?.suffix.startsWith(" water in."), JSON.stringify(made?.anchor));
hl = await painted(page);
check("new mark painted at once", hl["study-companion-yellow"]?.some((r) => r.text.includes("stomata")), JSON.stringify(hl["study-companion-yellow"]));
check("bar hidden and selection cleared", await page.evaluate(() => getSelection().isCollapsed && getComputedStyle(document.querySelector("study-companion-marker")).display === "none"));

// 3. A swatch: pink, on a single word inside <b>.
const bar2 = await selectAndMark(page, "#p1", "Plants make sugar", "#p1", "Plants make sugar");
// Bar: [dot Mark][y][g][b][p]: find the pink swatch through the elementFromPoint walk.
if (bar2) {
  // The last swatch (pink) sits at the right end of the bar: 4px padding, 20px wide.
  await page.mouse.click(bar2.x + bar2.w - 14, bar2.y + bar2.h / 2);
}
await sleep(1200);
saved = await marksOf(article.id);
const pinkMark = saved.find((m) => m.quote === "Plants make sugar");
check("colour swatch saves that colour", pinkMark?.color === "pink", JSON.stringify(pinkMark));

// 4. Reload: everything is found again.
await page.reload({ waitUntil: "load" });
await page.waitForFunction(() => CSS.highlights.size >= 2, { timeout: 10000 }).catch(() => {});
hl = await painted(page);
check("after reload: yellow mark found again", hl["study-companion-yellow"]?.some((r) => r.text.startsWith("stomata")), JSON.stringify(hl));
check("after reload: green still on #p2", hl["study-companion-green"]?.[0]?.at === "p2");
await page.screenshot({ path: `${OUT}/painted.png` });

// 5. Page changes after load: text inserted before the passage; ranges are redone.
await page.evaluate(() => { document.querySelector("#p2").before(Object.assign(document.createElement("p"), { textContent: "Inserted later: the leaf is green." })); document.querySelector("#p2").replaceChildren(document.createTextNode("Water enters through the roots and climbs to the leaf, where it is split.")); });
await sleep(2500);
hl = await painted(page);
check("after DOM change: green mark re-anchored to #p2", hl["study-companion-green"]?.[0]?.at === "p2" && hl["study-companion-green"][0].text === "the leaf", JSON.stringify(hl["study-companion-green"]));

// 6. A page without a session stays idle.
const other = await browser.newPage();
await other.goto(BASE + "other.html", { waitUntil: "load" });
await sleep(800);
const otherBar = await selectAndMark(other, "#o1", "Nobody", "#o1", "page");
check("no Mark bar on a page without a session", !otherBar && (await other.evaluate(() => CSS.highlights.size)) === 0);
await other.close();

// 7. Late content gets painted when it arrives.
const late = await browser.newPage();
await late.goto(BASE + "late.html", { waitUntil: "load" });
await late.waitForFunction(() => CSS.highlights.has("study-companion-pink"), { timeout: 8000 }).catch(() => {});
hl = await painted(late);
check("text that arrives late is painted", hl["study-companion-pink"]?.[0]?.text === "arrives late", JSON.stringify(hl));
await late.close();

// 8. The side panel, opened as a tab: list, status, reveal, note, colour, delete.
await page.bringToFront();
const panel = await browser.newPage();
await panel.setViewport({ width: 380, height: 900 });
await panel.goto(`chrome-extension://${extId}/panel.html`, { waitUntil: "load" });
await panel.waitForSelector("#sessions li", { timeout: 8000 });
// 💬: the conversation only. (The main click also brings the page's tab to the front, which
// would send this panel, a tab here, to the background; section 10 checks that.)
await panel.evaluate((title) => [...document.querySelectorAll("#sessions li")].find((li) => li.textContent.includes(title)).querySelector(".notes-only").click(), "Photosynthesis");
await panel.waitForFunction(() => document.querySelectorAll("#marks-list .mark").length >= 4, { timeout: 8000 }).catch(() => {});
await panel.evaluate(() => { document.querySelector("#marks").open = true; });
await sleep(1200);
const items = await panel.evaluate(() => [...document.querySelectorAll("#marks-list .mark")].map((li) => ({ quote: li.querySelector(".mark-quote").textContent, missing: li.classList.contains("missing"), note: li.querySelector(".mark-note")?.textContent || "" })));
check("panel lists all marks", items.length === 4, JSON.stringify(items));
check("missing mark shown as not found", items.find((i) => i.quote.startsWith("This sentence"))?.missing === true);
check("found marks not flagged", items.filter((i) => !i.quote.startsWith("This sentence")).every((i) => !i.missing));
check("list in page order", items[0].quote === "Plants make sugar" && items[items.length - 1].quote.startsWith("This sentence"), items.map((i) => i.quote.slice(0, 12)).join(" | "));
check("note shown", items.some((i) => i.note === "Second occurrence"));
check("count in summary", (await panel.$eval("#marks-count", (e) => e.textContent)) === "(4)");
console.log("· panel screenshot");
await panel.screenshot({ path: `${OUT}/panel.png` });
console.log("· back to the page");

// reveal: click the far mark after making one at the bottom of the page
await page.bringToFront();
await page.evaluate(() => document.querySelector("#far").scrollIntoView({ block: "center" }));
await sleep(300);
const bar3 = await selectAndMark(page, "#far", "far passage", "#far", "far passage");
if (bar3) await page.mouse.click(bar3.x + 30, bar3.y + bar3.h / 2);
await sleep(1200);
await page.evaluate(() => scrollTo(0, 0));
await sleep(500);
const count = await panel.$$eval("#marks-list .mark", (l) => l.length);
check("panel picks up a mark made on the page", count === 5, String(count));
await panel.evaluate(() => [...document.querySelectorAll("#marks-list .mark-quote")].find((b) => b.textContent === "far passage").click());
await sleep(1500);
const scrolled = await page.evaluate(() => ({ y: scrollY, focus: CSS.highlights.has("study-companion-focus") }));
check("clicking a mark scrolls the page to it", scrolled.y > 1500 && scrolled.focus, JSON.stringify(scrolled));
await panel.evaluate(() => [...document.querySelectorAll("#marks-list .mark-quote")].find((b) => b.textContent.startsWith("This sentence")).click());
await sleep(500);
check("clicking a missing mark explains", (await panel.$eval("#notice", (e) => !e.hidden && e.textContent)).includes("not on the page"));

// note
await panel.evaluate(() => { const li = [...document.querySelectorAll("#marks-list .mark")].find((l) => l.querySelector(".mark-quote").textContent === "far passage"); [...li.querySelectorAll("button")].find((b) => b.textContent === "Add note").click(); });
await panel.waitForSelector(".mark-note-input");
await panel.type(".mark-note-input", "Remember this one");
await panel.evaluate(() => [...document.querySelectorAll(".mark-edit-buttons button")].find((b) => b.textContent === "Save note").click());
await sleep(800);
saved = await marksOf(article.id);
check("note saved from the panel", saved.find((m) => m.quote === "far passage")?.note === "Remember this one");

// colour change repaints the page
await panel.evaluate(() => { const li = [...document.querySelectorAll("#marks-list .mark")].find((l) => l.querySelector(".mark-quote").textContent === "far passage"); li.querySelector('.swatch[aria-label="Colour blue"]').click(); });
await sleep(2000);
hl = await painted(page);
check("colour change repaints the page", hl["study-companion-blue"]?.some((r) => r.text === "far passage"), JSON.stringify(hl["study-companion-blue"]));

// ask about a mark
await panel.evaluate(() => { const li = [...document.querySelectorAll("#marks-list .mark")].find((l) => l.querySelector(".mark-quote").textContent === "far passage"); [...li.querySelectorAll("button")].find((b) => b.textContent === "Ask").click(); });
check("Ask shows the passage above the question box", await panel.$eval("#ask-about", (e) => !e.hidden && e.textContent.includes("far passage")));
await panel.screenshot({ path: `${OUT}/panel-ask.png` });

// delete (no note -> no confirm): "Plants make sugar"
await panel.evaluate(() => { const li = [...document.querySelectorAll("#marks-list .mark")].find((l) => l.querySelector(".mark-quote").textContent === "Plants make sugar"); li.querySelector(".mark-delete").click(); });
await sleep(2000);
saved = await marksOf(article.id);
hl = await painted(page);
check("delete removes it from server and page", !saved.some((m) => m.quote === "Plants make sugar") && !hl["study-companion-pink"], JSON.stringify(Object.keys(hl)));

// 9. Ink: draw mode from the page, strokes tied to text and pictures, undo, eraser,
// clicks going through when draw mode is off, reload and reflow.
const ARTICLE = BASE + "article.html";
const inkState = (url) => sw.evaluate(async (url) => {
  const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
  if (!tab) return null;
  const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [0] }, func: () => globalThis.__studyCompanionInk?.state() || null });
  return r ? r.result : null;
}, url);
const inkOf = async (id) => (await marksOf(id)).filter((m) => m.kind === "ink");
// The buttons of the ink layer, inside its closed shadow root: the DevTools protocol sees those.
async function inkButtons(p) {
  const cdp = await p.createCDPSession();
  const { root } = await cdp.send("DOM.getDocument", { depth: -1, pierce: true });
  const found = [];
  const walk = (node, inside) => {
    const here = inside || node.localName === "study-companion-ink";
    if (here && node.localName === "button") found.push(node);
    for (const child of node.children || []) walk(child, here);
    for (const shadow of node.shadowRoots || []) walk(shadow, here);
  };
  walk(root, false);
  const out = [];
  for (const node of found) {
    const box = await cdp.send("DOM.getBoxModel", { backendNodeId: node.backendNodeId }).catch(() => null);
    if (!box) continue; // hidden
    const attrs = {};
    for (let i = 0; i < (node.attributes || []).length; i += 2) attrs[node.attributes[i]] = node.attributes[i + 1];
    const text = (node.children || []).filter((c) => c.nodeType === 3).map((c) => c.nodeValue).join("");
    const q = box.model.border;
    out.push({ text, cls: attrs.class || "", label: attrs["aria-label"] || "", x: (q[0] + q[4]) / 2, y: (q[1] + q[5]) / 2 });
  }
  await cdp.detach();
  return out;
}
async function clickInk(p, test) {
  const target = (await inkButtons(p)).find(test);
  if (target) await p.mouse.click(target.x, target.y);
  await sleep(250);
  return Boolean(target);
}
async function draw(p, points) {
  await p.mouse.move(points[0][0], points[0][1]);
  await p.mouse.down();
  for (const [x, y] of points.slice(1)) await p.mouse.move(x, y, { steps: 3 });
  await p.mouse.up();
}
const boxOf = (p, sel, word, at = null) => p.evaluate((sel, word, at) => {
  const walker = document.createTreeWalker(document.querySelector(sel), NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const i = n.data.indexOf(word);
    if (i < 0) continue;
    const r = document.createRange();
    r.setStart(n, at == null ? i : i + at);
    r.setEnd(n, at == null ? i + word.length : i + at + 1);
    const b = r.getBoundingClientRect();
    return { left: b.left, top: b.top, right: b.right, bottom: b.bottom, width: b.width, height: b.height, sx: scrollX, sy: scrollY };
  }
  return null;
}, sel, word, at);
const rectOf = (p, sel) => p.$eval(sel, (e) => { const b = e.getBoundingClientRect(); return { left: b.left, top: b.top, right: b.right, bottom: b.bottom, width: b.width, sx: scrollX, sy: scrollY }; });
const near = (a, b, tolerance = 1.5) => Math.abs(a - b) <= tolerance;

await page.bringToFront();
await page.setViewport({ width: 1000, height: 800 });
await page.reload({ waitUntil: "load" });
await page.waitForFunction(() => CSS.highlights.size >= 2, { timeout: 10000 }).catch(() => {});
await sleep(600);
const tallBefore = await page.evaluate(() => document.scrollingElement.scrollHeight);

let buttons = await inkButtons(page);
const toggle = buttons.find((b) => b.cls === "toggle");
check("pen button shown on a studied page", Boolean(toggle), JSON.stringify(buttons.map((b) => b.cls || b.text)));
if (toggle) await page.mouse.click(toggle.x, toggle.y);
await sleep(300);
let ink = await inkState(ARTICLE);
check("pen button turns draw mode on", ink?.on === true, JSON.stringify(ink));
check("toolbar shown in draw mode", (await inkButtons(page)).some((b) => b.text === "Done"));

// circle a word
await page.evaluate(() => document.querySelector("#p5").scrollIntoView({ block: "center" }));
await sleep(300);
const word = await boxOf(page, "#p5", "ribulose");
const cx = (word.left + word.right) / 2, cy = (word.top + word.bottom) / 2, rx = word.width / 2 + 8, ry = word.height / 2 + 6;
await draw(page, Array.from({ length: 25 }, (_, i) => [cx + rx * Math.cos((i / 24) * 2 * Math.PI), cy + ry * Math.sin((i / 24) * 2 * Math.PI)]));
await sleep(1200);
let inkMarks = await inkOf(article.id);
const circled = inkMarks[inkMarks.length - 1];
check("stroke saved as an ink mark", inkMarks.length === 1 && circled?.anchor?.points?.length >= 60, `${inkMarks.length} strokes, ${circled?.anchor?.points?.length} numbers`);
check("stroke tied to the circled word", circled?.anchor?.text?.exact.startsWith("ribulose"), JSON.stringify(circled?.anchor?.text));
check("stroke keeps the text by it", circled?.quote.includes("ribulose"), circled?.quote);
check("drawing selected no text", await page.evaluate(() => getSelection().isCollapsed));
ink = await inkState(ARTICLE);
let placed = ink.strokes.find((st) => st.id === circled?.id);
check("stroke shown where it was drawn", placed && near(placed.x, cx - rx + word.sx) && near(placed.y, cy - ry + word.sy), JSON.stringify({ placed, expect: [cx - rx + word.sx, cy - ry + word.sy] }));

// a note in the margin, right of the paragraph
const p5 = await rectOf(page, "#p5");
await draw(page, [[p5.right + 50, p5.top + 4], [p5.right + 60, p5.top + 16], [p5.right + 70, p5.top + 4], [p5.right + 80, p5.top + 16]]);
await sleep(1000);
inkMarks = await inkOf(article.id);
const margin = inkMarks[inkMarks.length - 1];
check("margin stroke tied to the line beside it", inkMarks.length === 2 && margin.anchor.text?.exact.startsWith("ribulose") && margin.quote.length > 3, JSON.stringify({ text: margin.anchor.text, quote: margin.quote }));

// a pen with pressure
const chl = await boxOf(page, "#p1", "chlorophyll");
const cdp = await page.createCDPSession();
const penAt = (type, x, y, force) => cdp.send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, pointerType: "pen", force });
await penAt("mousePressed", chl.left, chl.bottom + 3, 0.1);
for (let i = 1; i <= 12; i += 1) await penAt("mouseMoved", chl.left + (i * chl.width) / 12, chl.bottom + 3, 0.1 + i * 0.07);
await penAt("mouseReleased", chl.right, chl.bottom + 3, 0);
await cdp.detach();
await sleep(1000);
inkMarks = await inkOf(article.id);
const penned = inkMarks[inkMarks.length - 1];
const pressures = (penned?.anchor?.points || []).filter((_, i) => i % 3 === 2);
check("pen pressure kept with the stroke", inkMarks.length === 3 && Math.max(...pressures) - Math.min(...pressures) > 0.4, JSON.stringify(pressures));
ink = await inkState(ARTICLE);
check("pressure stroke drawn with varying width", ink.strokes.find((st) => st.id === penned?.id)?.pressure === true);

// a picture: the stroke scales with it
await page.evaluate(() => document.querySelector("#pic").scrollIntoView({ block: "center" }));
await sleep(300);
const pic = await rectOf(page, "#pic");
await draw(page, [[pic.left + 60, pic.top + 40], [pic.left + 130, pic.top + 70], [pic.left + 200, pic.top + 100]]);
await sleep(1000);
inkMarks = await inkOf(article.id);
const onPic = inkMarks[inkMarks.length - 1];
check("stroke on a picture tied to the picture", onPic?.anchor?.element?.tag === "img" && onPic.quote.includes("A leaf"), JSON.stringify({ element: onPic?.anchor?.element, quote: onPic?.quote }));
await page.evaluate(() => { const img = document.querySelector("#pic"); img.style.width = "150px"; img.style.height = "auto"; });
await sleep(900);
const pic2 = await rectOf(page, "#pic");
ink = await inkState(ARTICLE);
placed = ink.strokes.find((st) => st.id === onPic?.id);
check("stroke on a picture scales with the picture", placed && near(placed.s, 0.5, 0.02) && near(placed.x, pic2.left + pic2.sx + 30) && near(placed.y, pic2.top + pic2.sy + 20), JSON.stringify({ placed, pic2 }));

// undo
await page.keyboard.down("Control");
await page.keyboard.press("z");
await page.keyboard.up("Control");
await sleep(1000);
inkMarks = await inkOf(article.id);
ink = await inkState(ARTICLE);
check("Ctrl+Z takes the last stroke back, on the page and the mini PC", !inkMarks.some((m) => m.id === onPic.id) && !ink.strokes.some((st) => st.id === onPic.id), `${inkMarks.length} left`);
await page.evaluate(() => { const img = document.querySelector("#pic"); img.style.width = ""; img.style.height = ""; });

// eraser: rub out the margin note, then undo brings it back
await page.evaluate(() => document.querySelector("#p5").scrollIntoView({ block: "center" }));
await sleep(300);
const p5b = await rectOf(page, "#p5");
check("eraser button in the toolbar", await clickInk(page, (b) => b.text === "Eraser"));
await draw(page, [[p5b.right + 65, p5b.top - 10], [p5b.right + 65, p5b.top + 30]]);
await sleep(1000);
inkMarks = await inkOf(article.id);
ink = await inkState(ARTICLE);
check("eraser removes the whole stroke it touches", inkMarks.length === 2 && !inkMarks.some((m) => m.id === margin.id) && ink.strokes.length === 2, `${inkMarks.length} on the mini PC, ${ink.strokes.length} on the page`);
check("eraser leaves other strokes alone", inkMarks.some((m) => m.id === circled.id) && inkMarks.some((m) => m.id === penned.id));
await clickInk(page, (b) => b.text.includes("Undo"));
await sleep(1200);
inkMarks = await inkOf(article.id);
const restored = inkMarks.find((m) => m.id !== circled.id && m.id !== penned.id);
check("undo brings a rubbed-out stroke back", inkMarks.length === 3 && restored?.anchor?.text?.exact === margin.anchor.text.exact, JSON.stringify(restored?.anchor?.text));

// a stroke over the button, then draw mode off: the button takes clicks again
await clickInk(page, (b) => b.text.includes("Pen"));
await page.evaluate(() => document.querySelector("#counter").scrollIntoView({ block: "center" }));
await sleep(300);
const counterBox = await rectOf(page, "#counter");
const bx = (counterBox.left + counterBox.right) / 2;
const by = await page.$eval("#counter", (e) => { const b = e.getBoundingClientRect(); return (b.top + b.bottom) / 2; });
await draw(page, [[counterBox.left - 10, by - 6], [bx, by + 6], [counterBox.right + 10, by - 6]]);
await sleep(1000);
check("drawing over a button does not press it", (await page.$eval("#counter", (e) => e.dataset.n)) === "0");
await clickInk(page, (b) => b.text === "Done");
ink = await inkState(ARTICLE);
check("Done turns draw mode off", ink.on === false);
await page.mouse.click(bx, by);
await sleep(200);
check("with draw mode off, clicks under the ink reach the page", (await page.$eval("#counter", (e) => e.dataset.n)) === "1");
check("the ink layer is not what the page hits", await page.evaluate((x, y) => document.elementFromPoint(x, y)?.id === "counter", bx, by));
check("ink does not make the page longer", (await page.evaluate(() => document.scrollingElement.scrollHeight)) === tallBefore);
await page.screenshot({ path: `${OUT}/ink.png` });

// reload: every stroke comes back in the same place
ink = await inkState(ARTICLE);
const beforeReload = Object.fromEntries(ink.strokes.map((st) => [st.id, st]));
await page.reload({ waitUntil: "load" });
await sleep(1500);
ink = await inkState(ARTICLE);
check("after reload: all strokes drawn again", ink?.strokes.length === 4 && ink.strokes.every((st) => beforeReload[st.id]), JSON.stringify(ink?.strokes.map((st) => st.id)));
check("after reload: in the same places", ink?.strokes.every((st) => beforeReload[st.id] && near(st.x, beforeReload[st.id].x, 1) && near(st.y, beforeReload[st.id].y, 1)), JSON.stringify(ink?.strokes));

// a narrower window: the text reflows and the circle follows its word
await page.evaluate(() => document.querySelector("#p5").scrollIntoView({ block: "center" }));
const wordWide = await boxOf(page, "#p5", "ribulose");
await page.setViewport({ width: 420, height: 800 });
await sleep(1200);
const wordNarrow = await boxOf(page, "#p5", "ribulose");
ink = await inkState(ARTICLE);
placed = ink.strokes.find((st) => st.id === circled.id);
const moved = Math.hypot(wordNarrow.left + wordNarrow.sx - wordWide.left - wordWide.sx, wordNarrow.top + wordNarrow.sy - wordWide.top - wordWide.sy);
check("narrow window: the word moved", moved > 30, `moved ${Math.round(moved)}px`);
check("narrow window: the circle is still around its word", placed && near(placed.x, wordNarrow.left + wordNarrow.sx - 8) && near(placed.y, wordNarrow.top + wordNarrow.sy - 6), JSON.stringify({ placed, wordNarrow }));
check("narrow window: margin note still tied to its text", ink.strokes.filter((st) => !st.approx && !st.hidden).length === 4);
check("ink does not widen the page", (await page.evaluate(() => document.scrollingElement.scrollWidth)) <= 420);
await page.screenshot({ path: `${OUT}/ink-narrow.png` });
await page.setViewport({ width: 1000, height: 800 });
await sleep(500);

// 10. The panel: sessions open their page, the drawings list, the Draw button. The panel is
// a tab here, so it goes to the background when it brings a page to the front: bring
// whichever is needed to the front before screenshots and scrolling (hidden tabs paint and
// animate nothing).
const tabCount = async () => (await sw.evaluate(() => chrome.tabs.query({}))).length;
const activeUrl = async () => (await sw.evaluate(async () => (await chrome.tabs.query({ active: true }))[0]?.url));
const home = async () => {
  await panel.bringToFront();
  await panel.evaluate(() => document.getElementById("back").click());
  await panel.waitForSelector("#sessions li .open", { timeout: 8000 });
};
const clickSession = (cls) => panel.evaluate((cls) => [...document.querySelectorAll("#sessions li")].find((li) => li.textContent.includes("Photosynthesis")).querySelector(cls).click(), cls);
await home();
let tabsBefore = await tabCount();
await clickSession(".open");
await sleep(1500);
check("clicking a session goes to its open tab", (await activeUrl()) === ARTICLE && (await tabCount()) === tabsBefore, `${await activeUrl()}, ${await tabCount()} tabs`);
await panel.waitForFunction(() => document.querySelectorAll("#ink-list .drawing").length > 0, { timeout: 8000, polling: 200 }).catch(() => {});
await panel.evaluate(() => { document.querySelector("#marks").open = true; });
const drawings = await panel.$$eval("#ink-list .drawing", (l) => l.map((li) => li.textContent));
check("panel lists the drawings", drawings.length >= 1 && drawings.some((d) => d.includes("strokes") && d.includes("ribulose")), JSON.stringify(drawings));
const countText = await panel.$eval("#marks-count", (e) => e.textContent);
check("panel counts marks and drawings", /^\(4 · \d drawings?\)$/.test(countText), countText);

// Draw button in the panel
await panel.evaluate(() => document.getElementById("draw").click());
await sleep(1500);
ink = await inkState(ARTICLE);
check("panel Draw button turns draw mode on in the page", ink?.on === true && (await panel.$eval("#draw", (e) => e.getAttribute("aria-pressed"))) === "true", JSON.stringify({ on: ink?.on }));
await panel.bringToFront();
await panel.screenshot({ path: `${OUT}/panel-ink.png` });
await panel.evaluate(() => document.getElementById("draw").click());
await sleep(1500);
ink = await inkState(ARTICLE);
check("and off again", ink?.on === false && (await panel.$eval("#draw", (e) => e.getAttribute("aria-pressed"))) === "false");

// Show a drawing: scrolls the page to it (from the bottom of the page)
await page.bringToFront();
await page.evaluate(() => scrollTo(0, document.scrollingElement.scrollHeight));
await sleep(300);
const bottom = await page.evaluate(() => scrollY);
await panel.evaluate(() => [...document.querySelectorAll("#ink-list .drawing")].find((li) => li.textContent.includes("ribulose"))?.querySelector(".mark-quote").click());
await sleep(1500);
const view = await page.evaluate(() => ({ top: scrollY, bottom: scrollY + innerHeight }));
ink = await inkState(ARTICLE);
placed = ink.strokes.find((st) => st.id === circled.id);
check("Show scrolls the page to the drawing", view.top < bottom - 500 && placed && placed.y >= view.top && placed.y <= view.bottom, JSON.stringify({ bottom, view, y: placed?.y }));

// Closed page: clicking the session opens it in a new tab, with its marks and ink
await page.close();
await sleep(300);
await home();
tabsBefore = await tabCount();
await clickSession(".notes-only");
await sleep(1000);
check("💬 opens the conversation without going to the page", (await tabCount()) === tabsBefore && !(await panel.$eval("#view-session", (e) => e.hidden)));
await home();
await clickSession(".open");
await sleep(3000);
check("clicking a session opens its page when it is not open", (await tabCount()) === tabsBefore + 1 && (await activeUrl()) === ARTICLE, `${await tabCount()} tabs, ${await activeUrl()}`);
const reopened = (await browser.pages()).find((p) => p.url() === ARTICLE);
if (reopened) await reopened.waitForFunction(() => CSS.highlights.size >= 2, { timeout: 8000, polling: 200 }).catch(() => {});
ink = await inkState(ARTICLE);
check("the reopened page draws the session's ink", ink?.strokes.length === 4, JSON.stringify(ink?.strokes?.length));
const reopenedMarks = reopened ? await painted(reopened) : {};
check("and paints its marks", Boolean(reopenedMarks["study-companion-green"]), JSON.stringify(Object.keys(reopenedMarks)));
if (reopened) await reopened.screenshot({ path: `${OUT}/reopened.png` });

// 11. The saved copy: printed from the tab, opened in the viewer, marks and ink on it.
const viewerOf = async (id) => (await browser.pages()).find((p) => p.url().includes(`/copy.html?session=${id}`));
const ready = (p) => p.waitForFunction(() => document.documentElement.dataset.ready === "true", { timeout: 30000, polling: 300 });
const live = reopened;
await panel.bringToFront();
check("no copy before saving one", (await panel.$eval("#copy-info", (e) => e.textContent)).includes("No saved copy"), await panel.$eval("#copy-info", (e) => e.textContent));
await live.bringToFront();
await panel.evaluate(() => document.getElementById("save-copy").click());
await panel.waitForFunction(() => document.getElementById("copy-info").textContent.startsWith("Copy of the page saved"), { timeout: 30000, polling: 300 }).catch(() => {});
const copyRes = await fetch(`${SERVER}/api/study/sessions/${article.id}/copy`, { headers: { Authorization: `Bearer ${TOKEN}` } });
const copyBytes = Buffer.from(await copyRes.arrayBuffer());
check("Save a copy prints the page to a PDF on the mini PC", copyRes.status === 200 && copyBytes.subarray(0, 5).toString() === "%PDF-", `${copyRes.status}, ${copyBytes.length} bytes`);
check("the panel shows the copy", (await panel.$eval("#copy-info", (e) => e.textContent)).startsWith("Copy of the page saved") && !(await panel.$eval("#open-copy", (e) => e.hidden)), await panel.$eval("#copy-info", (e) => e.textContent));

await panel.evaluate(() => document.getElementById("open-copy").click());
await sleep(1500);
const viewer = await viewerOf(article.id);
check("Open saved copy opens the viewer", Boolean(viewer));
viewer.on("console", (m) => { if (m.type() === "error") errors.push(`viewer console: ${m.text()}`); });
await ready(viewer).catch(() => {});
const shown = await viewer.evaluate(() => ({
  pages: document.querySelectorAll(".page").length,
  drawn: [...document.querySelectorAll(".page canvas")].filter((c) => c.width > 0).length,
  text: document.getElementById("pages").textContent,
  status: document.getElementById("status").hidden ? "" : document.getElementById("status").textContent,
}));
check("the copy shows its pages, drawn", shown.pages >= 1 && shown.drawn >= 1, JSON.stringify({ ...shown, text: shown.text.length }));
check("the copy has the page's text", shown.text.includes("ribulose") && shown.text.includes("Photosynthesis"));
await viewer.waitForFunction(() => CSS.highlights.size >= 2, { timeout: 10000, polling: 300 }).catch(() => {});
hl = await painted(viewer);
check("text marks made on the live page show on the copy", hl["study-companion-green"]?.some((r) => r.text === "the leaf"), JSON.stringify(hl));
await viewer.screenshot({ path: `${OUT}/copy.png` });
await sleep(800);
const copyItems = await panel.evaluate(() => [...document.querySelectorAll("#marks-list .mark")].map((li) => ({ quote: li.querySelector(".mark-quote").textContent, status: li.querySelector(".mark-status")?.textContent || "" })));
check("the panel says which marks are not on the copy", copyItems.find((i) => i.quote.startsWith("This sentence"))?.status === "Not found on the saved copy", JSON.stringify(copyItems));

// a text mark made on the copy is a mark of the session: the live page shows it too
await viewer.bringToFront();
const barCopy = await selectAndMark(viewer, "#pages", "chlorophyll", "#pages", "chlorophyll");
check("Mark bar on the copy", Boolean(barCopy));
if (barCopy) await viewer.mouse.click(barCopy.x + 30, barCopy.y + barCopy.h / 2);
await sleep(1200);
saved = await marksOf(article.id);
check("a text mark made on the copy is saved", saved.some((m) => m.kind === "text" && m.quote === "chlorophyll"), JSON.stringify(saved.filter((m) => m.kind === "text").map((m) => m.quote)));
await live.bringToFront();
await live.reload({ waitUntil: "load" });
await live.waitForFunction(() => [...CSS.highlights.values()].some((h) => [...h].some((r) => r.toString() === "chlorophyll")), { timeout: 8000, polling: 200 }).catch(() => {});
hl = await painted(live);
check("…and the live page paints it", Object.values(hl).flat().some((r) => r.text === "chlorophyll"), JSON.stringify(Object.keys(hl)));

// ink on the copy: tied to its sheet first, and to the text next to it; ink of the live
// page shown on the copy by its text, and the other way round
await viewer.bringToFront();
await viewer.evaluate(() => document.getElementById("page-1").scrollIntoView({ block: "start" }));
await sleep(300);
await panel.evaluate(() => document.getElementById("draw").click());
await sleep(1500);
let copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk?.state());
check("Draw works on the copy", copyInk?.on === true, JSON.stringify(copyInk));
const sheet = await rectOf(viewer, "#page-1");
await draw(viewer, [[sheet.left + 100, sheet.top + 150], [sheet.left + 160, sheet.top + 185], [sheet.left + 220, sheet.top + 170]]);
await sleep(1200);
inkMarks = await inkOf(article.id);
const onCopy = inkMarks.find((m) => m.anchor.surface === "copy");
check("a stroke on the copy is saved as the copy's, tied to its sheet", onCopy?.anchor?.element?.path === "#page-1" && near(onCopy.anchor.element.dx, 100), JSON.stringify(onCopy?.anchor?.element));
// a circle round a word on the copy
await viewer.evaluate(() => [...document.querySelectorAll(".textLayer span")].find((e) => e.textContent.includes("rubisco")).scrollIntoView({ block: "center" }));
await sleep(400);
const rub = await boxOf(viewer, "#pages", "rubisco");
{
  const rcx = (rub.left + rub.right) / 2, rcy = (rub.top + rub.bottom) / 2, rrx = rub.width / 2 + 7, rry = rub.height / 2 + 5;
  await draw(viewer, Array.from({ length: 25 }, (_, i) => [rcx + rrx * Math.cos((i / 24) * 2 * Math.PI), rcy + rry * Math.sin((i / 24) * 2 * Math.PI)]));
}
await sleep(1200);
inkMarks = await inkOf(article.id);
const byRubisco = inkMarks.find((m) => m.anchor.surface === "copy" && m.id !== onCopy?.id);
check("a stroke on the copy next to text is tied to its PDF page and to the word", /^#page-\d+$/.test(byRubisco?.anchor?.element?.path || "") &&
  byRubisco.anchor.text?.exact.startsWith("rubisco") && byRubisco.quote.includes("rubisco"), JSON.stringify({ element: byRubisco?.anchor?.element, text: byRubisco?.anchor?.text, quote: byRubisco?.quote }));

// From here on, nothing that only shows or lays out a stroke may save one.
await sw.evaluate(() => {
  if (!globalThis.__realFetch) globalThis.__realFetch = globalThis.fetch;
  globalThis.__saves = [];
  globalThis.fetch = async (url, init = {}) => {
    if (init.method && init.method !== "GET" && /\/marks(\/\d+)?$/.test(String(url))) globalThis.__saves.push(`${init.method} ${url}`);
    return globalThis.__realFetch(url, init);
  };
});
const saves = () => sw.evaluate(() => globalThis.__saves || []);
const inkCount = inkMarks.length;

// Where a stroke is, relative to a word, in heights of that word's characters: the same
// numbers on both surfaces mean the stroke sits round the same word.
const strokeBox = (mark, st) => {
  const flat = mark.anchor.points;
  const xs = flat.filter((_, i) => i % 3 === 0);
  const ys = flat.filter((_, i) => i % 3 === 1);
  return { left: st.x + Math.min(...xs) * st.s, top: st.y + Math.min(...ys) * st.s, right: st.x + Math.max(...xs) * st.s, bottom: st.y + Math.max(...ys) * st.s };
};
const relative = (box, w) => [box.left - w.left - w.sx, box.top - w.top - w.sy, box.right - w.right - w.sx, box.bottom - w.bottom - w.sy].map((d) => Math.round((d / w.height) * 100) / 100);
const sameRel = (a, b, tolerance = 0.35) => a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) <= tolerance);
const pageStrokes = inkMarks.filter((m) => (m.anchor.surface || "page") === "page");
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
const onCopyHere = (id) => copyInk.strokes.find((st) => st.id === id);
check("the copy shows its own ink, placed by its sheet", onCopyHere(onCopy?.id)?.surface === "copy" && !onCopyHere(onCopy?.id).hidden && onCopyHere(byRubisco?.id)?.surface === "copy",
  JSON.stringify(copyInk.strokes));
check("…and the live page's strokes that are tied to text on it", [circled, penned, restored].every((m) => onCopyHere(m.id)?.surface === "page" && !onCopyHere(m.id).hidden && !onCopyHere(m.id).approx),
  JSON.stringify({ page: pageStrokes.map((m) => [m.id, m.anchor.text?.exact]), shown: copyInk.strokes }));
// The circle round "ribulose" on the live page, and on the copy.
const liveWord = await boxOf(live, "#p5", "ribulose");
ink = await inkState(ARTICLE);
const liveRel = relative(strokeBox(circled, ink.strokes.find((st) => st.id === circled.id)), liveWord);
await viewer.evaluate(() => [...document.querySelectorAll(".textLayer span")].find((e) => e.textContent.includes("ribulose")).scrollIntoView({ block: "center" }));
await sleep(400);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
let copyWord = await boxOf(viewer, "#pages", "ribulose");
let copyRel = relative(strokeBox(circled, onCopyHere(circled.id)), copyWord);
check("a circle round a word on the live page is round the same word on the copy", sameRel(liveRel, copyRel),
  JSON.stringify({ liveRel, copyRel, liveH: liveWord.height, copyH: copyWord.height, s: onCopyHere(circled.id)?.s }));
await viewer.screenshot({ path: `${OUT}/copy-visiting.png` });
// The circle round "rubisco" on the copy, and on the live page.
await live.bringToFront();
await live.reload({ waitUntil: "load" });
ink = await waitFor(async () => { const st = await inkState(ARTICLE); return st?.strokes.some((x) => x.id === byRubisco?.id) ? st : null; }) || await inkState(ARTICLE);
const liveHere = (id) => ink.strokes.find((st) => st.id === id);
const rubCopyRel = relative(strokeBox(byRubisco, onCopyHere(byRubisco.id)), await boxOf(viewer, "#pages", "rubisco"));
const rubLive = await boxOf(live, "#p5", "rubisco");
const rubLiveRel = liveHere(byRubisco.id) ? relative(strokeBox(byRubisco, liveHere(byRubisco.id)), rubLive) : [];
check("a stroke drawn on the copy next to text shows next to it on the live page", liveHere(byRubisco.id)?.surface === "copy" && !liveHere(byRubisco.id).hidden && sameRel(rubCopyRel, rubLiveRel),
  JSON.stringify({ rubCopyRel, rubLiveRel, live: liveHere(byRubisco.id) }));
check("the live page still shows all of its own strokes", pageStrokes.every((m) => liveHere(m.id) && !liveHere(m.id).hidden), JSON.stringify(ink.strokes));
await live.evaluate(() => document.querySelector("#p5").scrollIntoView({ block: "center" }));
await sleep(300);
await live.screenshot({ path: `${OUT}/live-visiting.png` });

// zoom: the copy's own strokes grow with their sheet, exactly; a visiting one stays round its word
await viewer.bringToFront();
await viewer.keyboard.press("Escape");
await viewer.click("#zoom-in");
await viewer.click("#zoom-in");
await sleep(1200);
const sheet2 = await rectOf(viewer, "#page-1");
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk?.state());
placed = onCopyHere(onCopy.id);
const grow = sheet2.width / sheet.width;
check("zoom: the copy's stroke grows with its sheet, in place", grow > 1.1 && placed && near(placed.s, grow, 0.01) && near(placed.x, sheet2.left + sheet2.sx + 100 * grow) && near(placed.y, sheet2.top + sheet2.sy + 150 * grow), JSON.stringify({ grow, placed, sheet2 }));
{
  const el = byRubisco.anchor.element;
  const own = await rectOf(viewer, el.path);
  const k = own.width / el.w;
  const st = onCopyHere(byRubisco.id);
  check("zoom: the copy's stroke next to text still sits exactly on its PDF page", st && near(st.s, k, 0.01) && near(st.x, own.left + own.sx + el.dx * k) && near(st.y, own.top + own.sy + el.dy * k),
    JSON.stringify({ k, st, own }));
}
await viewer.evaluate(() => [...document.querySelectorAll(".textLayer span")].find((e) => e.textContent.includes("ribulose")).scrollIntoView({ block: "center" }));
await sleep(500);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
copyWord = await boxOf(viewer, "#pages", "ribulose");
copyRel = relative(strokeBox(circled, onCopyHere(circled.id)), copyWord);
check("zoom: the live page's circle is still round its word on the copy", sameRel(liveRel, copyRel) && near(onCopyHere(circled.id).s, (copyWord.height / liveWord.height), 0.15),
  JSON.stringify({ liveRel, copyRel, copyH: copyWord.height }));
await viewer.screenshot({ path: `${OUT}/copy-ink.png` });

// Show, with the copy in front: a drawing of the live page shown there by its text is shown on the copy
await panel.waitForFunction(() => [...document.querySelectorAll("#ink-list .drawing")].some((li) => li.textContent.includes("ribulose") && li.textContent.includes("Shown here too")), { timeout: 8000, polling: 200 }).catch(() => {});
const visitingItem = await panel.$$eval("#ink-list .drawing", (l) => l.map((li) => li.textContent).find((t) => t.includes("ribulose")) || "");
check("the panel says a drawing of the page is shown on the copy too", visitingItem.includes("on the page") && visitingItem.includes("Shown here too, by its text."), visitingItem);
await viewer.bringToFront();
await viewer.evaluate(() => scrollTo(0, document.scrollingElement.scrollHeight));
await sleep(300);
await panel.evaluate(() => [...document.querySelectorAll("#ink-list .drawing")].find((li) => li.textContent.includes("ribulose"))?.querySelector(".mark-quote").click());
await sleep(1500);
{
  const front = await activeUrl();
  const v = await viewer.evaluate(() => ({ top: scrollY, bottom: scrollY + innerHeight }));
  copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
  const st = onCopyHere(circled.id);
  check("Show goes to it on the copy in front", front.includes("/copy.html?session=") && st && st.y >= v.top && st.y <= v.bottom, JSON.stringify({ front, v, y: st?.y }));
}
check("showing and laying out strokes of the other surface saves nothing", (await saves()).length === 0 && (await inkOf(article.id)).length === inkCount &&
  copyInk.saving === 0 && copyInk.unsaved === 0, JSON.stringify(await saves()));

// Strokes of the live page tied to a picture, or with only their place, are not on the copy
const posted = [];
for (const body of [
  { kind: "ink", quote: onPic.quote, color: "green", anchor: onPic.anchor },
  { kind: "ink", quote: "", color: "blue", anchor: { surface: "page", width: 2.5, points: [0, 0, 0.5, 30, 10, 0.5, 60, 0, 0.5], doc: { x: 40, y: 60, vw: 1000 } } },
]) posted.push(await api(`/api/study/sessions/${article.id}/marks`, { method: "POST", body: JSON.stringify(body) }));
check("a picture stroke and a position-only stroke of the page are kept", posted[0]?.anchor?.element?.tag === "img" && !posted[0].anchor.text && posted[1]?.id && !posted[1].anchor.text, JSON.stringify(posted.map((m) => m?.anchor && Object.keys(m.anchor))));
await viewer.reload({ waitUntil: "load" });
await ready(viewer).catch(() => {});
copyInk = await waitFor(async () => { const st = await viewer.evaluate(() => globalThis.__studyCompanionInk?.state()); return st?.strokes.some((x) => x.id === circled.id) ? st : null; }) ||
  await viewer.evaluate(() => globalThis.__studyCompanionInk?.state());
check("…and not shown on the copy", posted.every((m) => !copyInk.strokes.some((st) => st.id === m.id && !st.hidden)), JSON.stringify(copyInk.strokes));
await home();
await panel.evaluate(() => [...document.querySelectorAll("#sessions li")].find((li) => li.textContent.includes("Photosynthesis")).querySelector(".notes-only").click());
await panel.waitForSelector("#view-session:not([hidden])", { timeout: 8000 }).catch(() => {});
await viewer.bringToFront();
await panel.waitForFunction(() => [...document.querySelectorAll("#ink-list .drawing")].some((li) => li.textContent.includes("(picture)") && li.textContent.includes("Only on the page.")), { timeout: 8000, polling: 200 }).catch(() => {});
{
  const items = await panel.$$eval("#ink-list .drawing", (l) => l.map((li) => li.textContent));
  const listed = items.reduce((n, t) => n + Number((/· (\d+) strokes?/.exec(t) || [0, 0])[1]), 0);
  check("…and still listed, saying where they are", items.some((t) => t.includes("(picture)") && t.includes("on the page") && t.includes("Only on the page.")) &&
    listed === (await inkOf(article.id)).length, JSON.stringify({ items, listed }));
}

// Rubbing out a stroke of the live page on the copy deletes it on both; undo brings it back on both
await viewer.evaluate(() => [...document.querySelectorAll(".textLayer span")].find((e) => e.textContent.includes("ribulose")).scrollIntoView({ block: "center" }));
await sleep(400);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
const liveBefore = (await inkState(ARTICLE)).strokes.find((st) => st.id === circled.id);
{
  const st = onCopyHere(circled.id);
  const [x0, y0] = circled.anchor.points;
  const at = await viewer.evaluate((x, y) => [x - scrollX, y - scrollY], st.x + x0 * st.s, st.y + y0 * st.s);
  await viewer.evaluate(() => globalThis.__studyCompanionInk.setMode(true));
  await clickInk(viewer, (b) => b.text === "Eraser");
  await draw(viewer, [[at[0] - 6, at[1]], [at[0] + 6, at[1]]]);
  await sleep(1200);
}
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
await live.bringToFront();
await live.reload({ waitUntil: "load" });
await sleep(1500);
ink = await inkState(ARTICLE);
check("the eraser on the copy rubs out a stroke of the live page, on both", !(await inkOf(article.id)).some((m) => m.id === circled.id) &&
  !copyInk.strokes.some((st) => st.id === circled.id) && ink && !ink.strokes.some((st) => st.id === circled.id), JSON.stringify({ copy: copyInk.strokes.map((st) => st.id), live: ink?.strokes.map((st) => st.id) }));
await viewer.bringToFront();
await viewer.keyboard.down("Control");
await viewer.keyboard.press("z");
await viewer.keyboard.up("Control");
await sleep(1500);
inkMarks = await inkOf(article.id);
const back = inkMarks[inkMarks.length - 1];
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
check("undo brings it back as the live page's stroke, as it was", back && back.id !== circled.id && back.anchor.surface === "page" &&
  JSON.stringify(back.anchor.text) === JSON.stringify(circled.anchor.text) && JSON.stringify(back.anchor.doc) === JSON.stringify(circled.anchor.doc) &&
  JSON.stringify(back.anchor.points) === JSON.stringify(circled.anchor.points) && !back.anchor.element, JSON.stringify(back?.anchor && { ...back.anchor, points: back.anchor.points.length }));
check("…shown on the copy again", copyInk.strokes.some((st) => st.id === back.id && st.surface === "page" && !st.hidden), JSON.stringify(copyInk.strokes));
await clickInk(viewer, (b) => b.text.includes("Pen"));
await viewer.evaluate(() => globalThis.__studyCompanionInk.setMode(false));
await live.bringToFront();
await live.reload({ waitUntil: "load" });
ink = await waitFor(async () => { const st = await inkState(ARTICLE); return st?.strokes.some((x) => x.id === back.id) ? st : null; }) || await inkState(ARTICLE);
{
  const st = ink.strokes.find((x) => x.id === back.id);
  check("…and on the live page, in its place", st && !st.hidden && near(st.x, liveBefore.x, 1) && near(st.y, liveBefore.y, 1), JSON.stringify({ st, liveBefore }));
}
await sw.evaluate(() => { if (globalThis.__realFetch) globalThis.fetch = globalThis.__realFetch; });
await viewer.bringToFront();
await sleep(500);
const inkTitles = await panel.$$eval("#ink-list .drawing .mark-quote", (l) => l.map((e) => e.textContent));
check("the panel says which drawing is on the copy", inkTitles.some((t) => t.includes("on the saved copy")) && inkTitles.some((t) => t.includes("on the page")), JSON.stringify(inkTitles));

// 11b. The live page's strokes on the copy at its largest zoom (the scale is not held back
// to the range a reflowing page needs): a circle, a pen stroke with pressure, a scribble
// across the lines of a paragraph, a circle round a word that is three times in the text.
// A stroke whose text is not on the copy is not searched for at every scroll or zoom step.
// Show from the live page goes to a drawing of the copy shown there.
const occurrences = (p, sel, word, at = 0) => p.evaluate((sel, word, at) => {
  const out = [];
  const walker = document.createTreeWalker(document.querySelector(sel), NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    for (let i = n.data.indexOf(word); i >= 0; i = n.data.indexOf(word, i + 1)) {
      const r = document.createRange();
      r.setStart(n, i + at);
      r.setEnd(n, i + at + 1);
      const b = r.getBoundingClientRect();
      out.push({ x: b.left + scrollX, y: b.top + scrollY, h: b.height });
    }
  }
  return out;
}, sel, word, at);
// Which occurrence of its word a stroke is drawn at: its origin less dx, dy at its scale.
const occurrenceOf = (st, hint, list) => list.findIndex((c) => near(st.x - hint.dx * st.s, c.x, 2) && near(st.y - hint.dy * st.s, c.y, 2));
// The live page's ink runs in the extension's own world there: reach it through the worker.
const liveMode = (on) => sw.evaluate(async (url, on) => {
  const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
  await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [0] }, func: (on) => globalThis.__studyCompanionInk?.setMode(on), args: [on] });
}, ARTICLE, on);
await live.bringToFront();
await live.evaluate(() => document.querySelector("#p4").scrollIntoView({ block: "center" }));
await sleep(300);
await liveMode(true);
{
  const w = await boxOf(live, "#p3", "leaf");
  const lx = (w.left + w.right) / 2, ly = (w.top + w.bottom) / 2, lrx = w.width / 2 + 5, lry = w.height / 2 + 4;
  await draw(live, Array.from({ length: 25 }, (_, i) => [lx + lrx * Math.cos((i / 24) * 2 * Math.PI), ly + lry * Math.sin((i / 24) * 2 * Math.PI)]));
  await sleep(1200);
  const para = await rectOf(live, "#p5");
  await draw(live, Array.from({ length: 13 }, (_, i) => [para.left + 40 + i * 25, i % 2 ? para.bottom - 5 : para.top + 5]));
  await sleep(1200);
}
await liveMode(false);
inkMarks = await inkOf(article.id);
const leafMark = inkMarks[inkMarks.length - 2];
const scribble = inkMarks[inkMarks.length - 1];
check("a circle round a word that is three times in the text is tied to it", leafMark?.anchor?.text?.exact.startsWith("leaf") && leafMark.anchor.surface === "page", JSON.stringify(leafMark?.anchor?.text));
check("a scribble across three lines is tied to the text at its middle", scribble?.anchor?.text && scribble.anchor.surface === "page", JSON.stringify(scribble?.anchor?.text));
ink = await inkState(ARTICLE);
const liveLeaf = ink.strokes.find((st) => st.id === leafMark.id);
const liveScribble = ink.strokes.find((st) => st.id === scribble.id);
const livePenned = ink.strokes.find((st) => st.id === penned.id);
const leafHint = leafMark.anchor.text;
const liveLeaves = await occurrences(live, "main", leafHint.exact, leafHint.at);
const liveChl = await boxOf(live, "#p1", "chlorophyll");
const livePara = { top: (await boxOf(live, "#p5", "In the", 0)), bottom: (await boxOf(live, "#p5", "burn")) };
// a stroke whose text is not on the copy, posted for the live page
const nowhere = await api(`/api/study/sessions/${article.id}/marks`, { method: "POST", body: JSON.stringify({ kind: "ink", quote: "", color: "black", anchor: {
  surface: "page", width: 2.5, points: [0, 0, 0.5, 20, 5, 0.5], doc: { x: 30, y: 30, vw: 1000 },
  text: { exact: "zqxwvutsr", at: 2, prefix: "", suffix: "", dx: -3, dy: -2, h: 18 } } }) });
// and one by a short word that is on the copy, but in text that is not
const elsewhere = await api(`/api/study/sessions/${article.id}/marks`, { method: "POST", body: JSON.stringify({ kind: "ink", quote: "", color: "black", anchor: {
  surface: "page", width: 2.5, points: [0, 0, 0.5, 20, 5, 0.5], doc: { x: 30, y: 60, vw: 1000 },
  text: { exact: "the", at: 1, prefix: "a sentence that was only ever on the live page, after ", suffix: " copy was saved, and is gone now", dx: -3, dy: -2, h: 18 } } }) });
const inkCount2 = (await inkOf(article.id)).length;
await sw.evaluate(() => {
  globalThis.__saves = [];
  globalThis.fetch = async (url, init = {}) => {
    if (init.method && init.method !== "GET" && /\/marks(\/\d+)?$/.test(String(url))) globalThis.__saves.push(`${init.method} ${url}`);
    return globalThis.__realFetch(url, init);
  };
});
await viewer.bringToFront();
await viewer.reload({ waitUntil: "load" });
await ready(viewer).catch(() => {});
await waitFor(async () => (await viewer.evaluate(() => globalThis.__studyCompanionInk?.state()))?.strokes.some((x) => x.id === nowhere.id));
// Count the searches for the missing stroke's word from here on.
await viewer.evaluate(() => {
  const text = globalThis.__studyCompanionMarks.text;
  const locate = text.locate;
  globalThis.__missing = 0;
  text.locate = (index, mark) => {
    if (mark.quote === "zqxwvutsr") globalThis.__missing += 1;
    return locate(index, mark);
  };
});
for (let i = 0; i < 11; i += 1) {
  await viewer.click("#zoom-in");
  await sleep(150);
}
await sleep(1200);
for (let i = 0; i < 12; i += 1) {
  await viewer.evaluate(() => scrollBy(0, 300));
  await sleep(120);
}
await sleep(800);
check("the copy is at its largest zoom", (await viewer.$eval("#zoom", (e) => e.textContent)) === "300%", await viewer.$eval("#zoom", (e) => e.textContent));
const missingSearches = await viewer.evaluate(() => globalThis.__missing);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
{
  const st = onCopyHere(nowhere.id);
  check("a stroke whose text is not on the copy is not drawn, nor searched for at every zoom and scroll step", st && st.hidden && st.surface === "page" && missingSearches <= 1,
    JSON.stringify({ st, missingSearches }));
  const other = onCopyHere(elsewhere.id);
  check("a stroke by a short word whose text round it is not on the copy is not drawn at another place of that word", other && other.hidden, JSON.stringify(other));
}
await viewer.evaluate(() => [...document.querySelectorAll(".textLayer span")].find((e) => e.textContent.includes("ribulose")).scrollIntoView({ block: "center" }));
await sleep(600);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
copyWord = await boxOf(viewer, "#pages", "ribulose");
{
  const k = copyWord.height / liveWord.height;
  const visiting = [back, penned, leafMark, scribble].map((m) => onCopyHere(m.id));
  check("largest zoom: the live page's strokes on the copy scale with its text, beyond twice", k > 2.2 && visiting.every((st) => st && !st.hidden && Math.abs(st.s / k - 1) < 0.06),
    JSON.stringify({ k, s: visiting.map((st) => st && st.s) }));
  copyRel = relative(strokeBox(back, onCopyHere(back.id)), copyWord);
  check("largest zoom: the circle is round its word", sameRel(liveRel, copyRel), JSON.stringify({ liveRel, copyRel }));
  const copyChl = await boxOf(viewer, "#pages", "chlorophyll");
  const pRel = [relative(strokeBox(penned, livePenned), liveChl), relative(strokeBox(penned, onCopyHere(penned.id)), copyChl)];
  check("largest zoom: the pen stroke with pressure is under its word", onCopyHere(penned.id).pressure && sameRel(pRel[0], pRel[1]), JSON.stringify(pRel));
  const copyLeaves = await occurrences(viewer, "#pages", leafHint.exact, leafHint.at);
  const at = [occurrenceOf(liveLeaf, leafHint, liveLeaves), occurrenceOf(onCopyHere(leafMark.id), leafHint, copyLeaves)];
  check("a word three times in the text: the circle is at the same one on both, and drawn once", liveLeaves.length === 3 && copyLeaves.length === 3 && at[0] === 2 && at[1] === 2 &&
    copyInk.strokes.filter((st) => st.id === leafMark.id).length === 1, JSON.stringify({ at, live: liveLeaves.length, copy: copyLeaves.length }));
  const copyPara = { top: await boxOf(viewer, "#pages", "In the", 0), bottom: await boxOf(viewer, "#pages", "burn") };
  // The scribble's top and bottom against the paragraph's first and last line, in line heights.
  const span = (mark, st, para) => {
    const b = strokeBox(mark, st);
    return [(b.top - para.top.top - para.top.sy) / para.top.height, (b.bottom - para.bottom.bottom - para.bottom.sy) / para.bottom.height].map((v) => Math.round(v * 100) / 100);
  };
  const spans = [span(scribble, liveScribble, livePara), span(scribble, onCopyHere(scribble.id), copyPara)];
  check("a scribble across a paragraph covers the same lines on the copy", sameRel(spans[0], spans[1], 0.6), JSON.stringify(spans));
}
await viewer.screenshot({ path: `${OUT}/copy-zoomed-visiting.png` });
for (let i = 0; i < 12 && (await viewer.$eval("#zoom", (e) => e.textContent)) !== "100%"; i += 1) {
  await viewer.click("#zoom-out");
  await sleep(150);
}
check("nothing saved while the copy showed, zoomed and scrolled the live page's strokes", (await saves()).length === 0 && (await inkOf(article.id)).length === inkCount2 &&
  copyInk.unsaved === 0 && copyInk.saving === 0, JSON.stringify(await saves()));
await sw.evaluate(() => { if (globalThis.__realFetch) globalThis.fetch = globalThis.__realFetch; });
// Show, with the live page in front: the copy's circle round "rubisco" is shown there
await live.bringToFront();
await live.evaluate(() => scrollTo(0, document.scrollingElement.scrollHeight));
await sleep(300);
await panel.waitForFunction(() => [...document.querySelectorAll("#ink-list .drawing")].some((li) => li.textContent.includes("on the saved copy") && li.textContent.includes("Shown here too")), { timeout: 8000, polling: 200 }).catch(() => {});
{
  const item = await panel.$$eval("#ink-list .drawing", (l) => l.map((li) => li.textContent).find((t) => t.includes("on the saved copy")) || "");
  check("the panel, with the live page in front, says the copy's drawing is shown here too", item.includes("Shown here too, by its text."), item);
}
await panel.evaluate(() => [...document.querySelectorAll("#ink-list .drawing")].find((li) => li.textContent.includes("on the saved copy"))?.querySelector(".mark-quote").click());
await sleep(1500);
{
  const front = await activeUrl();
  const v = await live.evaluate(() => ({ top: scrollY, bottom: scrollY + innerHeight }));
  const st = (await inkState(ARTICLE)).strokes.find((x) => x.id === byRubisco.id);
  check("Show goes to the copy's drawing on the live page in front", front === ARTICLE && st && !st.hidden && st.y >= v.top && st.y <= v.bottom, JSON.stringify({ front, v, st }));
}
await panel.bringToFront();
await panel.screenshot({ path: `${OUT}/panel-copy.png` });

// 12. A PDF: studied from its tab, kept as the session's copy, opened in the viewer
const pdfTab = await browser.newPage();
let pdfOpened = "ok";
await pdfTab.goto(BASE + "notes.pdf", { waitUntil: "load" }).catch((error) => { pdfOpened = error.message; });
await sleep(800);
console.log(`· PDF tab: ${pdfOpened}, ${pdfTab.url()}`);
await home();
await pdfTab.bringToFront();
await panel.evaluate(() => document.getElementById("study-page").click());
await sleep(4000);
const pdfSession = (await api("/api/study/sessions")).find((x) => x.url.endsWith("notes.pdf"));
check("studying a PDF makes a session that keeps the PDF as its copy", pdfSession?.copy?.kind === "pdf" && pdfSession.title === "Cell biology notes", JSON.stringify(pdfSession && { title: pdfSession.title, copy: pdfSession.copy }) + " " + (await panel.$eval("#notice", (e) => (e.hidden ? "" : e.textContent))));
const pdfViewer = pdfSession ? await viewerOf(pdfSession.id) : null;
if (pdfViewer) await ready(pdfViewer).catch(() => {});
const pdfShown = pdfViewer ? await pdfViewer.evaluate(() => ({ pages: document.querySelectorAll(".page").length, text: document.getElementById("pages").textContent })) : null;
check("the PDF opens in the viewer with its pages and text", pdfShown?.pages === 2 && pdfShown.text.includes("Mitochondria") && pdfShown.text.includes("Ribosomes"), JSON.stringify(pdfShown));
if (pdfViewer) await pdfViewer.screenshot({ path: `${OUT}/pdf.png` });

// Studying a page saves its copy by itself (on by default)
const otherTab = await browser.newPage();
await otherTab.goto(BASE + "other.html", { waitUntil: "load" });
await home();
await otherTab.bringToFront();
await panel.evaluate(() => document.getElementById("study-page").click());
await sleep(5000);
const otherSession = (await api("/api/study/sessions")).find((x) => x.url.endsWith("other.html"));
check("studying a page saves a copy of it by itself", otherSession?.copy?.kind === "print" && otherSession.copy.bytes > 500, JSON.stringify(otherSession?.copy));

// 13. Pages whose strokes the server used to refuse: emoji cut in half in the text around
// a stroke, a picture whose CSS path is longer than the server keeps, a drawing whose own
// box is almost nothing wide. Every stroke is saved, and drawn again after a reload.
const PEN = BASE + "pen.html";
const penSession = (await api("/api/study/sessions")).find((x) => x.url === PEN);
// Text and buttons inside the ink layer's closed shadow root, shown or not.
async function inkFind(p, test) {
  const cdp = await p.createCDPSession();
  const { root } = await cdp.send("DOM.getDocument", { depth: -1, pierce: true });
  const out = [];
  const textOf = (node) => (node.nodeType === 3 ? node.nodeValue : (node.children || []).map(textOf).join(""));
  const walk = (node, inside) => {
    const here = inside || node.localName === "study-companion-ink";
    if (here && node.nodeType === 1) {
      const attrs = {};
      for (let i = 0; i < (node.attributes || []).length; i += 2) attrs[node.attributes[i]] = node.attributes[i + 1];
      const item = { tag: node.localName, cls: attrs.class || "", hidden: "hidden" in attrs, text: textOf(node), node };
      if (test(item)) out.push(item);
    }
    for (const child of node.children || []) walk(child, here);
    for (const shadow of node.shadowRoots || []) walk(shadow, here);
  };
  walk(root, false);
  for (const item of out) {
    item.shown = Boolean(await cdp.send("DOM.getBoxModel", { backendNodeId: item.node.backendNodeId }).catch(() => null));
    delete item.node;
  }
  await cdp.detach();
  return out;
}
async function waitFor(test, wait = 8000) {
  const until = Date.now() + wait;
  for (;;) {
    const value = await test();
    if (value || Date.now() > until) return value;
    await sleep(250);
  }
}
const drawOnPage = async (p) => {
  await waitFor(async () => (await inkButtons(p)).some((b) => b.cls === "toggle"));
  return clickInk(p, (b) => b.cls === "toggle");
};
const zigzag = (x, y) => [[x, y], [x + 15, y + 8], [x + 30, y], [x + 45, y + 8]];

let penPage = await browser.newPage();
penPage.on("console", (m) => { if (m.type() === "error") errors.push(`pen console: ${m.text()}`); });
await penPage.setViewport({ width: 1000, height: 800 });
await penPage.goto(PEN, { waitUntil: "load" });
check("pen page: draw mode on", await drawOnPage(penPage) && (await inkState(PEN))?.on === true);
await penPage.evaluate(() => scrollTo(0, 0));
await sleep(300);
const emojiBox = await rectOf(penPage, "#emojis");
const emojiAt = [];
for (let i = 0; i < 12; i += 1) {
  const x = emojiBox.left + 20 + (i % 4) * ((emojiBox.width - 90) / 3);
  const y = Math.min(emojiBox.top + 20 + Math.floor(i / 4) * 70 + (i % 4) * 11, 780);
  emojiAt.push([x, y]);
  await draw(penPage, zigzag(x, y));
  await sleep(150);
}
let penInk = await waitFor(async () => { const list = await inkOf(penSession.id); return list.length >= 12 ? list : null; }) || await inkOf(penSession.id);
const emojiRe = /\p{Extended_Pictographic}/u;
check("strokes on emoji-dense text are all saved", penInk.length === 12, `${penInk.length} of 12`);
check("…tied to the text, with emoji kept whole", penInk.filter((m) => m.anchor.text).length >= 10 &&
  penInk.some((m) => emojiRe.test(m.anchor.text?.prefix + m.anchor.text?.suffix)) &&
  !penInk.some((m) => JSON.stringify([m.quote, m.anchor.text]).includes("�")),
  JSON.stringify(penInk.map((m) => m.anchor.text && [m.anchor.text.prefix.slice(-6), m.anchor.text.exact.slice(0, 6), m.anchor.text.suffix.slice(0, 6)])));
await penPage.evaluate(() => document.querySelector("#deep img").scrollIntoView({ block: "center" }));
await sleep(300);
const deepImg = await rectOf(penPage, "#deep img");
await draw(penPage, zigzag(deepImg.left + 100, deepImg.top + 60));
await sleep(1200);
penInk = await inkOf(penSession.id);
const onDeep = penInk[penInk.length - 1];
check("a stroke on a picture with a very long CSS path is saved, tied to it by its address", penInk.length === 13 &&
  onDeep.anchor.element?.tag === "img" && onDeep.anchor.element.path === "" && onDeep.anchor.element.src.endsWith("pic.svg"),
  JSON.stringify(onDeep?.anchor?.element));
await penPage.evaluate(() => document.querySelector("#under").scrollIntoView({ block: "center" }));
await sleep(300);
const under = await rectOf(penPage, "#under");
await draw(penPage, zigzag(under.left + 200, under.top + 20));
await sleep(1200);
penInk = await inkOf(penSession.id);
const onThin = penInk[penInk.length - 1];
check("a stroke over a drawing almost nothing wide is saved, tied to the text", penInk.length === 14 &&
  !onThin.anchor.element && Boolean(onThin.anchor.text), JSON.stringify({ element: onThin?.anchor?.element, text: onThin?.anchor?.text?.exact }));
await clickInk(penPage, (b) => b.text === "Done");
await penPage.reload({ waitUntil: "load" });
ink = await waitFor(async () => { const st = await inkState(PEN); return st?.strokes.length === 14 ? st : null; }) || await inkState(PEN);
check("after reload: every stroke of the pen page is drawn in its place", ink?.strokes.length === 14 && ink.strokes.every((st) => !st.approx && !st.hidden),
  JSON.stringify(ink?.strokes.filter((st) => st.approx || st.hidden)));

// 14. A stroke the server refuses. The worker's fetch is stubbed: first it refuses only a
// stroke with a text or element part (the worker sends it again without them), then every
// stroke, until "Try again".
const stub = (mode) => sw.evaluate((mode) => {
  if (!globalThis.__realFetch) globalThis.__realFetch = globalThis.fetch;
  globalThis.__stub = mode;
  globalThis.__posts = [];
  globalThis.fetch = async (url, init = {}) => {
    if (!globalThis.__stub || init.method !== "POST" || !/\/marks$/.test(String(url))) return globalThis.__realFetch(url, init);
    const body = JSON.parse(init.body);
    globalThis.__posts.push(body);
    if (globalThis.__stub === "slow") {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      return globalThis.__realFetch(url, init);
    }
    const hints = Boolean(body.anchor && (body.anchor.text || body.anchor.element));
    if (globalThis.__stub === "all" || (globalThis.__stub === "hints" && hints)) {
      const detail = [{ type: "less_than_equal", loc: ["body", "ink", "anchor", "text", "h"], msg: "Input should be less than or equal to 2000", input: 2400 }];
      return new Response(JSON.stringify({ detail }), { status: 422, headers: { "Content-Type": "application/json" } });
    }
    return globalThis.__realFetch(url, init);
  };
}, mode);
const posts = () => sw.evaluate(() => globalThis.__posts || []);

await home();
await panel.evaluate((title) => [...document.querySelectorAll("#sessions li")].find((li) => li.textContent.includes(title)).querySelector(".notes-only").click(), "Pen edge cases");
await panel.waitForSelector("#view-session:not([hidden])", { timeout: 8000 }).catch(() => {});
await penPage.bringToFront();
await penPage.evaluate(() => document.querySelector("#tail").scrollIntoView({ block: "center" }));
await sleep(300);
const tail = await rectOf(penPage, "#tail");
await stub("hints");
await drawOnPage(penPage);
await draw(penPage, zigzag(tail.left + 20, tail.top + 4));
await sleep(1500);
penInk = await inkOf(penSession.id);
let sent = await posts();
ink = await inkState(PEN);
check("a stroke refused for its anchor is sent again without the hints, and saved", penInk.length === 15 && !penInk[14].anchor.text &&
  sent.length === 2 && Boolean(sent[0].anchor.text) && !sent[1].anchor.text && !sent[1].anchor.element && Boolean(sent[1].anchor.doc) && ink.unsaved === 0,
  JSON.stringify({ saved: penInk.length, sent: sent.map((b) => Object.keys(b.anchor)), unsaved: ink.unsaved }));

await stub("all");
await draw(penPage, zigzag(tail.left + 120, tail.top + 4));
await sleep(1500);
ink = await inkState(PEN);
check("a refused stroke is counted as not saved, with the server's reason", ink.unsaved === 1 && ink.error === "anchor.text.h: Input should be less than or equal to 2000",
  JSON.stringify({ unsaved: ink.unsaved, error: ink.error }));
check("…drawn faded and dashed", (await inkFind(penPage, (n) => n.tag === "g" && n.cls.split(" ").includes("failed"))).length === 1);
await clickInk(penPage, (b) => b.text === "Done");
const warning = (await inkFind(penPage, (n) => n.cls === "unsaved"))[0];
check("the page says so, also with draw mode off", warning?.shown === true && warning.text.startsWith("1 stroke not saved") && warning.text.includes("Try again"), JSON.stringify(warning));
await penPage.screenshot({ path: `${OUT}/unsaved.png` });
const panelWarning = await waitFor(() => panel.evaluate(() => (document.getElementById("ink-unsaved").hidden ? "" : document.getElementById("ink-unsaved").textContent)));
check("the panel says so in Marks, opened", panelWarning.includes("1 stroke on the page not saved") && panelWarning.includes("anchor.text.h") &&
  (await panel.$eval("#marks", (e) => e.open)) && (await panel.$eval("#marks-count", (e) => e.textContent)).includes("1 not saved"), panelWarning);
let dialog = "";
penPage.once("dialog", (d) => { dialog = d.type(); d.dismiss().catch(() => {}); });
await penPage.close({ runBeforeUnload: true });
await sleep(1500);
check("leaving the page with a stroke not saved asks first", dialog === "beforeunload" && !penPage.isClosed(), `${dialog || "no dialog"}, closed: ${penPage.isClosed()}`);
await stub(null);
await clickInk(penPage, (b) => b.text === "Try again");
await sleep(1500);
penInk = await inkOf(penSession.id);
ink = await inkState(PEN);
check("Try again on the page saves it", penInk.length === 16 && ink.unsaved === 0 && !(await inkFind(penPage, (n) => n.cls === "unsaved"))[0]?.shown,
  JSON.stringify({ saved: penInk.length, unsaved: ink.unsaved }));
check("…and the panel's warning goes", await waitFor(() => panel.evaluate(() => document.getElementById("ink-unsaved").hidden)));

await stub("all");
await drawOnPage(penPage);
await draw(penPage, zigzag(tail.left + 220, tail.top + 4));
await clickInk(penPage, (b) => b.text === "Done");
await waitFor(() => panel.evaluate(() => !document.getElementById("ink-unsaved").hidden));
await panel.bringToFront();
await panel.screenshot({ path: `${OUT}/panel-unsaved.png` });
await penPage.bringToFront();
await stub(null);
await panel.evaluate(() => document.getElementById("ink-retry").click());
await sleep(1500);
penInk = await inkOf(penSession.id);
check("Try again in the panel saves it", penInk.length === 17 && (await inkState(PEN)).unsaved === 0, String(penInk.length));

// A refused stroke rubbed out: the warnings go, and the page is left without a question.
await penPage.bringToFront();
await stub("all");
await drawOnPage(penPage);
const tail2 = await rectOf(penPage, "#tail");
await draw(penPage, zigzag(tail2.left + 420, tail2.top + 4));
await sleep(1200);
const beforeRub = (await inkState(PEN)).unsaved;
await clickInk(penPage, (b) => b.text === "Eraser");
await draw(penPage, [[tail2.left + 435, tail2.top - 25], [tail2.left + 435, tail2.top + 35]]);
await sleep(800);
ink = await inkState(PEN);
check("a refused stroke rubbed out is no longer counted, and the page's warning goes", beforeRub === 1 && ink.unsaved === 0 &&
  !(await inkFind(penPage, (n) => n.cls === "unsaved"))[0]?.shown && (await inkOf(penSession.id)).length === 17,
  JSON.stringify({ beforeRub, unsaved: ink.unsaved }));
check("…and the panel's", await waitFor(() => panel.evaluate(() => document.getElementById("ink-unsaved").hidden)));
await clickInk(penPage, (b) => b.text === "Done");
await stub(null);
dialog = "";
const onDialog = (d) => { dialog = d.type(); d.accept().catch(() => {}); };
penPage.on("dialog", onDialog);
await penPage.reload({ waitUntil: "load" });
penPage.off("dialog", onDialog);
check("with nothing unsaved the page is left without a question", dialog === "", dialog);

// The saved copy: a refused stroke there gets the same warnings, and "Try again" in the
// panel goes through the viewer.
await home();
await panel.evaluate(() => [...document.querySelectorAll("#sessions li")].find((li) => li.textContent.includes("Photosynthesis")).querySelector(".notes-only").click());
await panel.waitForSelector("#view-session:not([hidden])", { timeout: 8000 }).catch(() => {});
await viewer.bringToFront();
await viewer.evaluate(() => document.getElementById("page-1").scrollIntoView({ block: "start" }));
await sleep(300);
const copyBefore = (await inkOf(article.id)).filter((m) => m.anchor.surface === "copy").length;
await stub("all");
await viewer.evaluate(() => globalThis.__studyCompanionInk.setMode(true));
const sheet3 = await rectOf(viewer, "#page-1");
await draw(viewer, zigzag(sheet3.left + 120, sheet3.top + 260));
await sleep(1200);
await viewer.evaluate(() => globalThis.__studyCompanionInk.setMode(false));
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
const copyWarning = (await inkFind(viewer, (n) => n.cls === "unsaved"))[0];
check("a refused stroke on the copy: counted, and the viewer says so with draw mode off", copyInk.unsaved === 1 && copyWarning?.shown === true &&
  copyWarning.text.startsWith("1 stroke not saved"), JSON.stringify({ unsaved: copyInk.unsaved, warning: copyWarning }));
const copyPanelWarning = await waitFor(() => panel.evaluate(() => (document.getElementById("ink-unsaved").hidden ? "" : document.getElementById("ink-unsaved").textContent)));
check("…and the panel, naming the saved copy", copyPanelWarning.includes("1 stroke on the saved copy not saved"), copyPanelWarning);
await stub(null);
await panel.evaluate(() => document.getElementById("ink-retry").click());
await sleep(1500);
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk.state());
const copyAfter = (await inkOf(article.id)).filter((m) => m.anchor.surface === "copy").length;
check("Try again in the panel saves the copy's stroke", copyAfter === copyBefore + 1 && copyInk.unsaved === 0 &&
  !(await inkFind(viewer, (n) => n.cls === "unsaved"))[0]?.shown, JSON.stringify({ copyBefore, copyAfter, unsaved: copyInk.unsaved }));

// A page more than a million pixels long: a stroke at the bottom keeps its true place.
const TALL = BASE + "tall.html";
const tallSession = (await api("/api/study/sessions")).find((x) => x.url === TALL);
const tallPage = await browser.newPage();
tallPage.on("console", (m) => { if (m.type() === "error") errors.push(`tall console: ${m.text()}`); });
await tallPage.setViewport({ width: 1000, height: 800 });
await tallPage.goto(TALL, { waitUntil: "load" });
await tallPage.evaluate(() => document.getElementById("far").scrollIntoView({ block: "center" }));
await sleep(300);
await drawOnPage(tallPage);
const far = await rectOf(tallPage, "#far");
await draw(tallPage, zigzag(far.left + 60, far.top + 4));
await sleep(1200);
const tallInk = await inkOf(tallSession.id);
const farY = far.top + far.sy + 4;
check("a stroke more than a million pixels down is saved at its place", tallInk.length === 1 && farY > 1_000_000 && near(tallInk[0].anchor.doc.y, farY, 3),
  JSON.stringify({ saved: tallInk.length, y: tallInk[0]?.anchor?.doc, expected: farY }));
await tallPage.close();
await penPage.bringToFront();

// 15. A save still under way when the page is closed is finished by the worker.
await penPage.evaluate(() => document.querySelector("#tail").scrollIntoView({ block: "center" }));
await sleep(300);
const tail3 = await rectOf(penPage, "#tail");
await stub("slow");
await drawOnPage(penPage);
await draw(penPage, zigzag(tail3.left + 320, tail3.top + 4));
await sleep(300);
const saving = (await inkState(PEN)).saving;
await penPage.close();
await sleep(3500);
penInk = await inkOf(penSession.id);
check("a stroke still being saved when its page closes is saved", saving === 1 && penInk.length === 18, JSON.stringify({ saving, saved: penInk.length }));
await stub(null);

// 17. The whole page in the copy: text that scrolls inside boxes (an app shell, nested
// boxes, a shadow root), inside frames of this site and of another, lazy pictures, and
// bars fixed or sticky at the top. After the copy the page is exactly as it was.
const wholeSessions = Object.fromEntries((await api("/api/study/sessions")).filter((x) => x.url.startsWith(BASE)).map((x) => [x.url.slice(BASE.length), x]));
// Every element of every frame (open shadow roots too): attributes, the computed styles
// the unfolding touches, scroll positions; and the window's scroll and style sheets.
const snapshot = (p) => Promise.all(p.frames().map((f) => f.evaluate(() => {
  const out = [];
  const roots = [document];
  while (roots.length) {
    const walker = document.createTreeWalker(roots.pop(), NodeFilter.SHOW_ELEMENT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (n.localName.startsWith("study-companion-")) continue; // the extension's own
      if (n.shadowRoot) roots.push(n.shadowRoot);
      const cs = getComputedStyle(n);
      out.push([n.localName, [...n.attributes].map((a) => `${a.name}=${a.value}`).join(" "), cs.position, cs.display, cs.overflowY, cs.height, cs.maxHeight,
        cs.top, cs.bottom, n.scrollTop, n.scrollLeft, n.shadowRoot ? n.shadowRoot.querySelectorAll("style").length : ""].join("|"));
    }
  }
  return JSON.stringify({ url: location.href, x: scrollX, y: scrollY, sheets: document.styleSheets.length, out });
}).catch((e) => `frame error: ${e.message}`)));
// The stored copy, read back with PDF.js in the panel: the text of each page, and how many
// pictures it holds.
const copyOf = (id) => panel.evaluate(async (id) => {
  const res = await fetch(`${config.server}/api/study/sessions/${id}/copy`, { headers: { Authorization: `Bearer ${config.token}` } });
  if (!res.ok) return { pages: [], text: "", images: 0, bytes: 0 };
  const bytes = new Uint8Array(await res.arrayBuffer());
  const raw = new TextDecoder("latin1").decode(bytes);
  const pdfjs = await import(chrome.runtime.getURL("vendor/pdfjs/pdf.min.mjs"));
  pdfjs.GlobalWorkerOptions.workerSrc = chrome.runtime.getURL("vendor/pdfjs/pdf.worker.min.mjs");
  const doc = await pdfjs.getDocument({ data: bytes, isEvalSupported: false, standardFontDataUrl: chrome.runtime.getURL("vendor/pdfjs/standard_fonts/") }).promise;
  const pages = [];
  for (let n = 1; n <= doc.numPages; n += 1) pages.push((await (await doc.getPage(n)).getTextContent()).items.map((i) => i.str).join(" ").replace(/\s+/g, " "));
  doc.destroy();
  return { pages, text: pages.join(" "), images: (raw.match(/\/Subtype\s*\/Image/g) || []).length, bytes: raw.length };
}, id);
async function saveWhole(file, prepare = null) {
  const session = wholeSessions[file];
  const p = await browser.newPage();
  p.on("console", (m) => { if (m.type() === "error") errors.push(`${file} console: ${m.text()}`); });
  // As a tab of your own: no viewport set by Puppeteer (the copy sets the printed page's
  // width while it measures the frames, and clears it afterwards).
  await p.setViewport(null);
  await p.goto(BASE + file, { waitUntil: "load" });
  await sleep(600);
  const extra = prepare ? await prepare(p) : null;
  await sleep(300);
  const before = await snapshot(p);
  const height = await p.evaluate(() => innerHeight);
  await p.bringToFront();
  const started = Date.now();
  const notice = await panel.evaluate(async (id, url) => {
    const session = await api(`/api/study/sessions/${id}`);
    const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
    document.getElementById("notice").hidden = true;
    await saveCopy(session, tab);
    return document.getElementById("notice").hidden ? "" : document.getElementById("notice").textContent;
  }, session.id, BASE + file);
  const took = Date.now() - started;
  const heightAfter = await p.evaluate(() => innerHeight);
  await sleep(300);
  const after = await snapshot(p);
  const copy = await copyOf(session.id);
  const same = before.length === after.length && before.every((frame, i) => frame === after[i]);
  const firstDiff = same ? "" : (() => {
    for (let i = 0; i < Math.max(before.length, after.length); i += 1) {
      if (before[i] === after[i]) continue;
      const [a, b] = [before[i] || "", after[i] || ""];
      let k = 0;
      while (k < a.length && a[k] === b[k]) k += 1;
      return `frame ${i}: …${a.slice(Math.max(0, k - 80), k + 120)} ≠ …${b.slice(Math.max(0, k - 80), k + 120)}`;
    }
    return "";
  })();
  return { p, session, notice, copy, same, firstDiff: `${firstDiff} (window ${height}, after ${heightAfter})`, took, extra };
}
const times = (text, phrase) => text.split(phrase).length - 1;
const has = (copy, ...phrases) => phrases.every((phrase) => copy.text.includes(phrase));
const sheetOf = (copy, phrase) => copy.pages.findIndex((text) => text.includes(phrase));

// (f) A sticky header on a page that scrolls the usual way: nothing to open out, and the
// header is printed once. (First: Chrome's "started debugging" bar is up from here on.)
let whole = await saveWhole("sticky.html", (p) => p.evaluate(() => scrollTo(0, 1500)));
check("sticky header: the copy holds the page, with the header once", has(whole.copy, "The sticky page ends with this marker sentence.") && times(whole.copy.text, "Sticky header bar") === 1,
  JSON.stringify({ header: times(whole.copy.text, "Sticky header bar"), pages: whole.copy.pages.length }));
check("sticky header: afterwards the page is as it was, scrolled where it was", whole.same && (await whole.p.evaluate(() => scrollY)) === 1500, whole.firstDiff);
await whole.p.close();

// (a) An app shell: html and body as tall as the window, overflow hidden, a fixed header
// and side bar, and the lesson scrolling in a box, scrolled half way.
whole = await saveWhole("shell.html", (p) => p.evaluate(() => { document.getElementById("main").scrollTop = 5000; }));
check("app shell: the copy holds the lesson to its last sentence", has(whole.copy, "The shell lesson ends with this marker sentence.", "Shell paragraph 1:", "Shell paragraph 400:") && whole.copy.pages.length > 10,
  JSON.stringify({ pages: whole.copy.pages.length, notice: whole.notice, last: whole.copy.pages.at(-1)?.slice(-200) }));
check("app shell: the fixed header is printed once, not on every page", times(whole.copy.text, "Course header bar") === 1 && times(whole.copy.text, "Lesson list") === 1,
  JSON.stringify({ header: times(whole.copy.text, "Course header bar"), side: times(whole.copy.text, "Lesson list") }));
check("app shell: afterwards the page is as it was (styles, attributes, scroll positions)", whole.same && (await whole.p.evaluate(() => document.getElementById("main").scrollTop)) === 5000, whole.firstDiff);
check("app shell: no notice, and it took a reasonable time", whole.notice === "" && whole.took < 20000, JSON.stringify({ notice: whole.notice, took: whole.took }));
// The seeded mark on the lesson's last sentence is painted on the copy.
const shellViewer = await browser.newPage();
shellViewer.on("console", (m) => { if (m.type() === "error") errors.push(`shell viewer console: ${m.text()}`); });
await shellViewer.setViewport({ width: 1000, height: 900 });
await shellViewer.goto(`chrome-extension://${extId}/copy.html?session=${whole.session.id}`, { waitUntil: "load" });
await ready(shellViewer).catch(() => {});
await shellViewer.waitForFunction(() => [...CSS.highlights.values()].some((h) => [...h].some((r) => r.toString().includes("marker sentence"))), { timeout: 15000, polling: 300 }).catch(() => {});
hl = await painted(shellViewer);
check("app shell: a mark on the last sentence of the inner box is painted on the copy", Object.values(hl).flat().some((r) => r.text === "The shell lesson ends with this marker sentence."), JSON.stringify(hl));
await shellViewer.evaluate(() => [...document.querySelectorAll(".page")].at(-1)?.scrollIntoView({ block: "end" }));
await sleep(1500);
await shellViewer.screenshot({ path: `${OUT}/whole-shell-last.png` });
await shellViewer.evaluate(() => document.getElementById("page-1")?.scrollIntoView({ block: "start" }));
await sleep(1500);
await shellViewer.screenshot({ path: `${OUT}/whole-shell-first.png` });
await shellViewer.close();
await whole.p.close();

// (b) Nested boxes: an outer box held at the window's edges, a box inside it, and a box in
// an open shadow root; each scrolled somewhere.
whole = await saveWhole("nested.html", (p) => p.evaluate(() => {
  document.getElementById("outer").scrollTop = 900;
  document.getElementById("inner").scrollTop = 200;
  document.getElementById("host").shadowRoot.getElementById("shadow-box").scrollTop = 150;
}));
check("nested boxes: the copy holds the inner box, the shadow root's box and the outer box to their ends",
  has(whole.copy, "The inner box ends with this marker sentence.", "Inner paragraph 1:", "The shadow box ends with this marker sentence.", "Shadow paragraph 1.", "The outer box ends with this marker sentence.", "Closing paragraph 40:"),
  JSON.stringify({ pages: whole.copy.pages.length, notice: whole.notice, text: whole.copy.text.slice(-300) }));
check("nested boxes: afterwards the page is as it was", whole.same, whole.firstDiff);
await whole.p.close();

// (c) A frame of this site with a long page in it.
whole = await saveWhole("frame-same.html", (p) => p.frames().find((f) => f.url().endsWith("framed.html")).evaluate(() => scrollTo(0, 700)));
check("same-site frame: the copy holds the framed page to its end, and the text after the frame",
  has(whole.copy, "Framed paragraph 1:", "The framed page of this site ends with this marker sentence.", "Text after the frame of this site."),
  JSON.stringify({ pages: whole.copy.pages.length, notice: whole.notice, text: whole.copy.text.slice(0, 300) }));
check("same-site frame: what follows the frame is printed after it, not over it", sheetOf(whole.copy, "Text after the frame of this site.") >= sheetOf(whole.copy, "The framed page of this site ends with this marker sentence."),
  JSON.stringify([sheetOf(whole.copy, "Text after the frame of this site."), sheetOf(whole.copy, "The framed page of this site ends with this marker sentence.")]));
check("same-site frame: afterwards the page and the frame are as they were", whole.same, whole.firstDiff);
await whole.p.close();

// (d) A frame of another site, inside a box that scrolls under a fixed header, with a box
// of its own that scrolls.
whole = await saveWhole("frame-cross.html", async (p) => {
  await p.evaluate(() => { document.getElementById("main").scrollTop = 300; });
  const inner = p.frames().find((f) => f.url().includes("scm-other"));
  await inner.evaluate(() => { scrollTo(0, 500); document.getElementById("box").scrollTop = 120; });
  return { origins: p.frames().map((f) => new URL(f.url()).origin) };
});
check("other-site frame: it is another origin", new Set(whole.extra.origins).size === 2, JSON.stringify(whole.extra));
check("other-site frame: the copy holds its page, the box in it, and the text after it",
  has(whole.copy, "Other-site paragraph 1:", "The other site's frame ends with this marker sentence.", "The box in the other site's frame ends with this marker sentence.", "Text after the frame of the other site.", "Intro paragraph 1:"),
  JSON.stringify({ pages: whole.copy.pages.length, notice: whole.notice, text: whole.copy.text.slice(-400) }));
check("other-site frame: what follows the frame is printed after it, not over it", sheetOf(whole.copy, "Text after the frame of the other site.") >= sheetOf(whole.copy, "The other site's frame ends with this marker sentence."),
  JSON.stringify([sheetOf(whole.copy, "Text after the frame of the other site."), sheetOf(whole.copy, "The other site's frame ends with this marker sentence.")]));
check("other-site frame: the fixed header is printed once", times(whole.copy.text, "Player header bar") === 1, String(times(whole.copy.text, "Player header bar")));
check("other-site frame: afterwards the page and the frame are as they were", whole.same, whole.firstDiff);
await whole.p.close();
{
  // How the frame runs on from one sheet to the next, in the viewer.
  const v = await browser.newPage();
  await v.setViewport({ width: 1000, height: 900 });
  await v.goto(`chrome-extension://${extId}/copy.html?session=${whole.session.id}`, { waitUntil: "load" });
  await ready(v).catch(() => {});
  await v.evaluate(() => { const sheet = document.getElementById("page-3"); if (sheet) scrollTo(0, sheet.getBoundingClientRect().top + scrollY - 450); });
  await sleep(1500);
  await v.screenshot({ path: `${OUT}/whole-frame-cross.png` });
  await v.close();
}

// (e) Pictures that load late, far down a box that scrolls.
whole = await saveWhole("lazy.html", (p) => p.evaluate(() => [...document.images].filter((i) => i.complete && i.naturalWidth > 0).length));
check("lazy pictures: not loaded before the copy", whole.extra === 0, String(whole.extra));
check("lazy pictures: the copy holds them all, and the text to its end", whole.copy.images >= 4 && has(whole.copy, "The lazy page ends with this marker sentence."),
  JSON.stringify({ images: whole.copy.images, pages: whole.copy.pages.length, notice: whole.notice }));
check("lazy pictures: afterwards the page is as it was (still loading=lazy)", whole.same && (await whole.p.evaluate(() => [...document.images].every((i) => i.getAttribute("loading") === "lazy"))), whole.firstDiff);
await whole.p.close();

// (g) A page whose scripts redraw it when the window changes: a box sized on resize, a side
// bar that folds away for good in a narrow window (or when print styles hide it), a list
// that draws only the rows in view. The copy neither narrows the window nor shows it print
// styles, and the page looks again once it is put back.
whole = await saveWhole("responsive.html", (p) => p.evaluate(() => { document.getElementById("main").scrollTop = 1500; document.getElementById("list").scrollTop = 4000; }));
check("responsive page: the copy holds the lesson to its end", has(whole.copy, "Responsive paragraph 1:", "The responsive lesson ends with this marker sentence."), JSON.stringify({ pages: whole.copy.pages.length, notice: whole.notice }));
check("responsive page: afterwards the side bar is not folded, the list draws its rows in view, all as it was",
  whole.same && (await whole.p.evaluate(() => !document.getElementById("side").classList.contains("folded") && document.querySelector(".row").textContent === "Virtual row 201")), whole.firstDiff);
await whole.p.close();

// (h) A page that scrolls the usual way, with boxes that hide on purpose (a cropped picture,
// a clamped teaser, a ticker): it is printed as it always was.
whole = await saveWhole("decor.html");
check("decorated page: the copy holds the page, and the boxes that hide on purpose still hide",
  has(whole.copy, "Decorated paragraph 40:", "The decorated page ends with this marker sentence.") && !has(whole.copy, "Clamped paragraph 30:") && !has(whole.copy, "Ticker slide three"),
  JSON.stringify({ pages: whole.copy.pages.length, clamped: has(whole.copy, "Clamped paragraph 30:"), ticker: has(whole.copy, "Ticker slide three") }));
check("decorated page: afterwards the page is as it was", whole.same, whole.firstDiff);
await whole.p.close();

// (i) The tab goes to another page while the copy is being made: no copy of that page is
// kept for the session, and the panel says why.
{
  const p = await browser.newPage();
  await p.setViewport(null);
  await p.goto(BASE + "shell.html", { waitUntil: "load" });
  await sleep(600);
  await p.bringToFront();
  const saving = panel.evaluate(async (id, url) => {
    const session = await api(`/api/study/sessions/${id}`);
    const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
    document.getElementById("notice").hidden = true;
    await saveCopy(session, tab);
    return document.getElementById("notice").hidden ? "" : document.getElementById("notice").textContent;
  }, wholeSessions["shell.html"].id, BASE + "shell.html");
  await sleep(300);
  await p.goto(BASE + "other.html", { waitUntil: "load" }).catch(() => {});
  const notice = await saving;
  const copy = await copyOf(wholeSessions["shell.html"].id);
  check("a tab that goes to another page during the copy: no copy of that page, and the panel says so",
    /^No copy saved: the tab went to another page/.test(notice) && has(copy, "The shell lesson ends with this marker sentence.") && !has(copy, "Nobody studies this page"), JSON.stringify({ notice, pages: copy.pages.length }));
  await p.close();
}

// 17. The mind map made from the marks. A lesson like the one in his screenshot: passages
// marked through the Mark bar under two headings (an h2 and a bold line), one before any
// heading, and one mark saved before marks kept their heading. The keywords come from a
// fake model (fake_model.py), which writes down what it was asked.
{
  const LESSON = BASE + "lesson.html";
  const lessonSession = (await api("/api/study/sessions")).find((x) => x.url === LESSON);
  const asked = () => {
    try {
      return readFileSync(`${OUT}/fake-model.jsonl`, "utf8").trim().split("\n").filter(Boolean).map((line) => JSON.parse(line));
    } catch {
      return [];
    }
  };
  // The fake model's keywords (see fake_model.py).
  const headingKey = (text) => text.split(/: | – | — | - /)[0].trim().toLowerCase();
  const quoteKey = (text) => (text.match(/[\p{L}\p{N}]+/gu) || []).filter((w) => w.length > 3).slice(0, 3).join(" ").toLowerCase();
  const H1 = "Image token cost: Calculate before you commit";
  const H2 = "Ways to send an image: When each is right";
  const lesson = await browser.newPage();
  await lesson.setViewport({ width: 1000, height: 800 });
  lesson.on("console", (m) => { if (m.type() === "error") errors.push(`lesson console: ${m.text()}`); });
  await lesson.goto(LESSON, { waitUntil: "load" });
  await lesson.waitForFunction(() => CSS.highlights.has("study-companion-blue"), { timeout: 10000 }).catch(() => {});
  const markOn = async (p, sel, start, end = start) => {
    const at = await selectAndMark(p, sel, start, sel, end);
    if (at) await p.mouse.click(at.x + 30, at.y + at.h / 2);
    await sleep(1000);
    return (await marksOf(lessonSession.id)).find((m) => m.quote === (start === end ? start : null) || (m.quote.startsWith(start) && m.quote.endsWith(end)));
  };
  const stray = await markOn(lesson, "#intro", "Read this lesson once", "Friday");
  const m1 = await markOn(lesson, "#c1", "split into tiles", "512 pixels");
  const m2 = await markOn(lesson, "#c2", "A large screenshot", "page of text");
  const m3 = await markOn(lesson, "#c3", "Shrink the picture first");
  const w1 = await markOn(lesson, "#w1", "Base64 inside the request");
  const w2 = await markOn(lesson, "#w2", "A link to the picture", "small");
  const legacy = (await marksOf(lessonSession.id)).find((m) => m.quote === "The Files API uploads a picture once");
  check("map: six passages marked through the Mark bar", [stray, m1, m2, m3, w1, w2].every(Boolean), JSON.stringify([stray, m1, m2, m3, w1, w2].map((m) => m?.quote)));
  check("map: a mark under an h2 keeps that heading, level 2", m1?.anchor?.heading?.text === H1 && m1.anchor.heading.level === 2, JSON.stringify(m1?.anchor));
  check("map: a mark under a bold line keeps it as its heading, level 0, past a hidden h2", w1?.anchor?.heading?.text === H2 && w1.anchor.heading.level === 0, JSON.stringify(w1?.anchor?.heading));
  check("map: a mark before any heading keeps none", stray && !("heading" in stray.anchor), JSON.stringify(stray?.anchor));
  // One in green, from the list's swatches (the panel calls the same).
  await api(`/api/study/sessions/${lessonSession.id}/marks/${m2.id}`, { method: "PATCH", body: JSON.stringify({ color: "green" }) });

  // The panel on this session, the page last in front (the panel is a tab here).
  const mpanel = await browser.newPage();
  await mpanel.setViewport({ width: 380, height: 900 });
  mpanel.on("console", (m) => { if (m.type() === "error") errors.push(`map panel console: ${m.text()}`); });
  await mpanel.goto(`chrome-extension://${extId}/panel.html`, { waitUntil: "load" });
  await mpanel.waitForSelector("#sessions li", { timeout: 8000 });
  await lesson.bringToFront();
  await mpanel.bringToFront();
  await mpanel.evaluate(() => [...document.querySelectorAll("#sessions li")].find((li) => li.querySelector("strong").textContent === "Vision lesson").querySelector(".notes-only").click());
  await mpanel.waitForFunction(() => document.querySelectorAll("#marks-list .mark").length === 7, { timeout: 8000 }).catch(() => {});
  await sleep(800);
  check("map: the button says Mind map before there is one", (await mpanel.$eval("#make-map", (b) => b.textContent)) === "Mind map" && !(await mpanel.$eval("#make-map", (b) => b.disabled)));
  check("map: no map box before there is a map", await mpanel.$eval("#map-box", (e) => e.hidden));
  const mapOf = () => mpanel.evaluate(() => [...document.querySelectorAll("#map-outline details.mm-branch")].map((d) => ({
    label: d.querySelector("summary strong").textContent,
    hover: d.querySelector("summary").title,
    heading: d.querySelector(".mm-heading").textContent,
    children: [...d.querySelectorAll(".mm-mark")].map((b) => ({ id: Number(b.dataset.markId), label: b.querySelector(".mm-label").textContent, title: b.title, dot: b.querySelector(".mm-dot").style.getPropertyValue("--dot") })),
  })));
  const pressed = asked().length;
  await mpanel.evaluate(() => document.getElementById("make-map").click());
  await mpanel.waitForFunction(() => !document.getElementById("map-box").hidden && document.querySelector("#map-outline .mm-mark"), { timeout: 8000 }).catch(() => {});
  const early = { status: await mpanel.$eval("#map-status", (e) => (e.hidden ? "" : e.textContent)), map: await mapOf() };
  check("map: at once, the map with first words while the keywords are written", early.status.startsWith("Writing keywords") && early.map.length === 3 && early.map[0].label === "Image token cost",
    JSON.stringify(early));
  check("map: the button waits while the keywords are written", await mpanel.$eval("#make-map", (b) => b.disabled));
  await mpanel.waitForFunction(() => document.getElementById("map-status").hidden, { timeout: 15000, polling: 200 }).catch(() => {});
  let map = await mapOf();
  const quoteOf = Object.fromEntries((await marksOf(lessonSession.id)).map((m) => [m.id, m.quote]));
  check("map: two headings in page order, then Other marks", JSON.stringify(map.map((b) => b.label)) === JSON.stringify([headingKey(H1), headingKey(H2), "Other marks"]), JSON.stringify(map.map((b) => b.label)));
  check("map: each heading's marks in page order (the old mark found its heading on the page)",
    JSON.stringify(map[0]?.children.map((c) => c.id)) === JSON.stringify([m1.id, m2.id, m3.id]) &&
    JSON.stringify(map[1]?.children.map((c) => c.id)) === JSON.stringify([w1.id, w2.id, legacy.id]) &&
    JSON.stringify(map[2]?.children.map((c) => c.id)) === JSON.stringify([stray.id]), JSON.stringify(map.map((b) => b.children.map((c) => c.id))));
  check("map: the keywords are the model's", map.flatMap((b) => b.children).every((c) => c.label === quoteKey(quoteOf[c.id])), JSON.stringify(map.flatMap((b) => b.children.map((c) => c.label))));
  check("map: a heading's full text on hover", map[0]?.hover === H1 && map[0]?.heading === H1 && map[2]?.hover === "Marks with no heading found above them", JSON.stringify(map.map((b) => b.hover)));
  check("map: each passage in the colour it was marked in", map[0]?.children[1]?.dot === "#3cc86e" && map[1]?.children[2]?.dot === "#4696ff", JSON.stringify(map.map((b) => b.children.map((c) => c.dot))));
  check("map: the old mark got its heading on the mini PC", (await marksOf(lessonSession.id)).find((m) => m.id === legacy.id)?.anchor?.heading?.text === H2);
  const firstAsk = asked().slice(pressed);
  check("map: one request for the keywords, of the two headings and seven passages", firstAsk.length === 1 && firstAsk[0].headings.length === 2 && firstAsk[0].marks.length === 7, JSON.stringify(firstAsk));
  check("map: no message added to the conversation", (await api(`/api/study/sessions/${lessonSession.id}`)).messages.length === 1);
  check("map: the button now says Update map", (await mpanel.$eval("#make-map", (b) => b.textContent)) === "Update map");
  await mpanel.screenshot({ path: `${OUT}/map-panel.png` });
  await mpanel.screenshot({ path: `${OUT}/map-panel-full.png`, fullPage: true });

  // A note: the passage's tooltip is its full text and the note; a click shows them and
  // goes to the passage on the page.
  await mpanel.evaluate((id) => changeMark(marks.find((m) => m.id === id), { note: "Bigger costs more" }), m2.id);
  await mpanel.waitForFunction((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`)?.title.includes("Note:"), { timeout: 8000 }, m2.id).catch(() => {});
  const child = await mpanel.evaluate((id) => {
    const b = document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`);
    b.focus();
    return { title: b.title, focused: document.activeElement === b };
  }, m2.id);
  check("map: hovering or focusing a passage gives its full text and note", child.focused && child.title === `${m2.quote}\n\nNote: Bigger costs more`, JSON.stringify(child));
  await lesson.evaluate(() => scrollTo(0, 0));
  await mpanel.evaluate((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`).click(), m3.id);
  const focused = await waitFor(() => lesson.evaluate(() => CSS.highlights.has("study-companion-focus") && [...CSS.highlights.get("study-companion-focus")][0].toString()), 6000);
  check("map: clicking a passage shows it on the page", focused === m3.quote, String(focused));
  const opened = await mpanel.evaluate((id) => {
    const b = document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`);
    const more = b.nextElementSibling;
    return { expanded: b.getAttribute("aria-expanded"), shown: !more.hidden, quote: more.querySelector("blockquote").textContent };
  }, m3.id);
  check("map: …and opens its full text under it", opened.expanded === "true" && opened.shown && opened.quote === m3.quote, JSON.stringify(opened));
  await mpanel.evaluate((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`).click(), m2.id);
  const withNote = await mpanel.evaluate((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`).nextElementSibling.querySelector(".mm-note")?.textContent, m2.id);
  check("map: …with the note", withNote === "Bigger costs more", String(withNote));
  await mpanel.screenshot({ path: `${OUT}/map-panel-open.png` });

  // A new mark between the first two, and one deleted: the map follows.
  const labelsBefore = Object.fromEntries((await mapOf()).flatMap((b) => [[b.label, b.label], ...b.children.map((c) => [c.id, c.label])]));
  await lesson.bringToFront();
  const m1b = await markOn(lesson, "#c1b", "Each tile costs about the same");
  check("map: a new mark keeps its heading", m1b?.anchor?.heading?.text === H1, JSON.stringify(m1b?.anchor?.heading));
  await mpanel.bringToFront();
  await mpanel.waitForFunction(() => document.getElementById("make-map").textContent === "Update map (1 new)", { timeout: 8000 }).catch(() => {});
  check("map: the button counts the new mark", (await mpanel.$eval("#make-map", (b) => b.textContent)) === "Update map (1 new)", await mpanel.$eval("#make-map", (b) => b.textContent));
  await mpanel.evaluate((id) => deleteMark(marks.find((m) => m.id === id)), w2.id);
  await mpanel.waitForFunction((id) => !document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`), { timeout: 8000 }, w2.id).catch(() => {});
  check("map: a deleted mark leaves the map without Update", !(await mapOf()).some((b) => b.children.some((c) => c.id === w2.id)));
  const beforeUpdate = asked().length;
  await lesson.bringToFront();
  await mpanel.bringToFront();
  await mpanel.evaluate(() => document.getElementById("make-map").click());
  await mpanel.waitForFunction(() => document.getElementById("map-status").hidden && document.getElementById("make-map").textContent === "Update map", { timeout: 15000, polling: 200 }).catch(() => {});
  map = await mapOf();
  const secondAsk = asked().slice(beforeUpdate);
  check("map: Update asks the model only about the new mark", secondAsk.length === 1 && secondAsk[0].headings.length === 0 && JSON.stringify(secondAsk[0].marks) === JSON.stringify([m1b.id]), JSON.stringify(secondAsk));
  check("map: the new mark is second under its heading", JSON.stringify(map[0]?.children.map((c) => c.id)) === JSON.stringify([m1.id, m1b.id, m2.id, m3.id]), JSON.stringify(map[0]?.children.map((c) => c.id)));
  const labelsAfter = Object.fromEntries(map.flatMap((b) => [[b.label, b.label], ...b.children.map((c) => [c.id, c.label])]));
  check("map: every other keyword is unchanged", Object.entries(labelsBefore).every(([key, label]) => Number(key) === w2.id || labelsAfter[key] === label) && labelsAfter[m1b.id] === quoteKey(m1b.quote),
    JSON.stringify({ labelsBefore, labelsAfter }));

  // Full size: the map in its own tab; a click shows the passage, and goes to it.
  await mpanel.evaluate(() => document.getElementById("map-open").click());
  const full = await waitFor(async () => (await browser.pages()).find((p) => p.url().endsWith(`mindmap.html#${lessonSession.id}/marks`)) || null);
  check("map: Open full size opens its tab", Boolean(full));
  if (full) {
    full.on("console", (m) => { if (m.type() === "error") errors.push(`full map console: ${m.text()}`); });
    await full.setViewport({ width: 1200, height: 800 });
    await full.waitForSelector("svg .mm-node", { timeout: 8000 }).catch(() => {});
    await sleep(300);
    const svgInfo = await full.evaluate((id) => ({
      central: document.querySelectorAll("svg .mm-central").length,
      parents: document.querySelectorAll("svg .mm-d1").length,
      children: document.querySelectorAll("svg .mm-d2").length,
      childTitle: document.querySelector(`svg .mm-d2[data-mark-id="${id}"] title`)?.textContent,
      title: document.title,
    }), m2.id);
    check("map: the full map has the title, three branches and seven passages", svgInfo.central === 1 && svgInfo.parents === 3 && svgInfo.children === 7 && svgInfo.title === "Mind map: Vision lesson", JSON.stringify(svgInfo));
    check("map: a passage's tooltip there is its full text and note", svgInfo.childTitle === `${m2.quote}\n\nNote: Bigger costs more`, svgInfo.childTitle);
    await full.screenshot({ path: `${OUT}/map-full.png` });
    await full.evaluate((id) => document.querySelector(`svg .mm-d2[data-mark-id="${id}"]`).dispatchEvent(new MouseEvent("click", { bubbles: true })), m1.id);
    const note = await full.evaluate(() => ({ hidden: document.getElementById("note").hidden, label: document.getElementById("note-label").textContent, quote: document.getElementById("note-quote").textContent, show: !document.getElementById("note-show").hidden }));
    check("map: clicking a passage there shows its full text", !note.hidden && note.quote === m1.quote && note.label === quoteKey(m1.quote) && note.show, JSON.stringify(note));
    await full.screenshot({ path: `${OUT}/map-full-note.png` });
    await lesson.evaluate(() => scrollTo(0, document.body.scrollHeight));
    await full.evaluate(() => document.getElementById("note-show").click());
    const shownThere = await waitFor(() => lesson.evaluate(() => CSS.highlights.has("study-companion-focus") && [...CSS.highlights.get("study-companion-focus")][0].toString()), 8000);
    check("map: Show on the page goes to the passage, with the panel open", shownThere === m1.quote && (await full.$eval("#note-hint", (e) => e.hidden)), String(shownThere));
    await full.close();
  }

  // The kinds of heading: role=heading, a bold or larger line, and in frames.
  const KINDS = BASE + "headings.html";
  const kindsSession = (await api("/api/study/sessions")).find((x) => x.url === KINDS);
  const kinds = await browser.newPage();
  await kinds.setViewport({ width: 1000, height: 900 });
  await kinds.goto(KINDS, { waitUntil: "load" });
  await sleep(1200);
  const kindMark = async (sel, text) => {
    const at = await selectAndMark(kinds, sel, text, sel, text);
    if (at) await kinds.mouse.click(at.x + 30, at.y + at.h / 2);
    await sleep(1000);
    return (await marksOf(kindsSession.id)).find((m) => m.quote === text)?.anchor?.heading || null;
  };
  // In a frame: select there; the Mark bar is placed in the frame, so add where it sits.
  const frameMark = async (frameSel, sel, text) => {
    const frame = await (await kinds.$(frameSel)).contentFrame();
    const box = await kinds.$eval(frameSel, (f) => { const r = f.getBoundingClientRect(); return { x: r.left + f.clientLeft, y: r.top + f.clientTop }; });
    await sleep(500);
    const at = await selectAndMark(frame, sel, text, sel, text);
    if (at) await kinds.mouse.click(box.x + at.x + 30, box.y + at.y + at.h / 2);
    await sleep(1000);
    return (await marksOf(kindsSession.id)).find((m) => m.quote === text)?.anchor?.heading || null;
  };
  const role = await kindMark("#q1", "Which way of sending");
  check("map: a heading by role=heading, with its aria-level", role?.text === "Practice questions" && role.level === 3, JSON.stringify(role));
  const bold = await kindMark("#s1", "under a line styled bold");
  check("map: a line in bold type (font-weight) is a heading", bold?.text === "A line in bold type" && bold.level === 0, JSON.stringify(bold));
  const big = await kindMark("#b1", "under a line in larger type");
  check("map: a line in larger type is a heading", big?.text === "A larger line" && big.level === 0, JSON.stringify(big));
  const framed = await frameMark("#own", "#f1", "Text inside the frame");
  check("map: in a frame, the heading in the frame", framed?.text === "Framed heading" && framed.level === 3, JSON.stringify(framed));
  const bare = await frameMark("#bare", "#f2", "a frame that has no heading");
  check("map: in a frame with none, the heading above the frame (same site)", bare?.text === "Framed part" && bare.level === 2, JSON.stringify(bare));
  await kinds.close();

  // The saved copy (a PDF printed from the tab): a passage marked there takes the larger
  // printed line above it as its heading.
  await lesson.bringToFront();
  await mpanel.evaluate(async (id, url) => {
    const session = await api(`/api/study/sessions/${id}`);
    const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
    await saveCopy(session, tab);
  }, lessonSession.id, LESSON);
  const lessonCopy = await browser.newPage();
  await lessonCopy.setViewport({ width: 1000, height: 900 });
  lessonCopy.on("console", (m) => { if (m.type() === "error") errors.push(`lesson copy console: ${m.text()}`); });
  await lessonCopy.goto(`chrome-extension://${extId}/copy.html?session=${lessonSession.id}`, { waitUntil: "load" });
  await ready(lessonCopy).catch(() => {});
  await sleep(800);
  const tagged = await lessonCopy.evaluate(() => [...document.querySelectorAll("[data-study-heading]")].map((s) => s.textContent).join("|"));
  check("map: the copy tags its larger lines as headings", tagged.includes("Image token cost") && !tagged.includes("Every picture"), tagged);
  const atCopy = await selectAndMark(lessonCopy, "#pages", "Shrink the picture", "#pages", "Shrink the picture");
  if (atCopy) await lessonCopy.mouse.click(atCopy.x + 30, atCopy.y + atCopy.h / 2);
  await sleep(1200);
  const onCopy = (await marksOf(lessonSession.id)).find((m) => m.quote === "Shrink the picture");
  check("map: a mark made on the copy takes the printed heading above it", onCopy?.anchor?.heading?.text === H1 && onCopy.anchor.heading.level === 0, JSON.stringify(onCopy?.anchor?.heading));
  await lessonCopy.close();

  // Going to a passage from the map: on the page when it is there, else on the saved copy;
  // a passage on neither says so.
  await lesson.bringToFront();
  await lesson.evaluate(() => document.getElementById("c3").remove()); // the passage leaves the page
  await sleep(2500);
  await mpanel.bringToFront();
  await mpanel.evaluate((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`).click(), m3.id);
  const copyTab = await waitFor(async () => (await browser.pages()).find((p) => p.url().includes(`copy.html?session=${lessonSession.id}`)) || null, 10000);
  const onCopyShown = copyTab && await waitFor(() => copyTab.evaluate(() => CSS.highlights.has("study-companion-focus") && [...CSS.highlights.get("study-companion-focus")][0].toString().replace(/\s+/g, " ")), 45000);
  check("map: a passage gone from the page is shown on the saved copy", onCopyShown === m3.quote, String(onCopyShown));
  const nowhere = await api(`/api/study/sessions/${lessonSession.id}/marks`, { method: "POST", body: JSON.stringify({
    kind: "text", quote: "A passage printed on no page at all", color: "pink", anchor: { prefix: "", suffix: "", heading: { text: H1, level: 2 } },
  }) });
  await mpanel.bringToFront();
  await mpanel.evaluate(() => loadMap());
  await mpanel.waitForFunction(() => document.getElementById("make-map").textContent === "Update map (1 new)", { timeout: 8000 }).catch(() => {});
  await mpanel.evaluate(() => document.getElementById("make-map").click());
  await mpanel.waitForFunction((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`) && document.getElementById("map-status").hidden, { timeout: 15000, polling: 200 }, nowhere.id).catch(() => {});
  await mpanel.evaluate((id) => document.querySelector(`#map-outline .mm-mark[data-mark-id="${id}"]`).click(), nowhere.id);
  const said = await waitFor(() => mpanel.evaluate(() => (document.getElementById("notice").hidden ? "" : document.getElementById("notice").textContent)), 20000);
  check("map: a passage on neither the page nor the copy says so", said.startsWith("This passage is on neither the page nor the saved copy"), said);
  if (copyTab) await copyTab.close();
  await mpanel.evaluate(() => { document.getElementById("notice").hidden = true; });

  // A session with no marks: a hint, the older map from the conversation offered, no map.
  const plain = (await api("/api/study/sessions")).find((x) => x.title === "Sticky header");
  await mpanel.bringToFront();
  await mpanel.evaluate(() => document.getElementById("back").click());
  await mpanel.waitForSelector("#sessions li .notes-only", { timeout: 8000 });
  await mpanel.evaluate(() => [...document.querySelectorAll("#sessions li")].find((li) => li.querySelector("strong").textContent === "Sticky header").querySelector(".notes-only").click());
  await sleep(1200);
  await mpanel.evaluate(() => {
    globalThis.__mapPosts = 0;
    const real = globalThis.fetch;
    globalThis.fetch = (url, init = {}) => {
      if (init.method === "POST" && /\/map$/.test(String(url))) globalThis.__mapPosts += 1;
      return real(url, init);
    };
  });
  await mpanel.evaluate(() => document.getElementById("make-map").click());
  await sleep(500);
  const hint = await mpanel.evaluate(() => ({
    box: !document.getElementById("map-box").hidden,
    hint: document.getElementById("map-hint").hidden ? "" : document.querySelector("#map-hint p").textContent,
    draft: !document.getElementById("map-draft").hidden,
    posts: globalThis.__mapPosts,
    stale: ["map-status", "map-thumb", "map-buttons"].filter((id) => !document.getElementById(id).hidden).concat(document.querySelector("#map-outline > *") ? ["outline"] : []),
  }));
  check("map: with no marks, a hint and the map from the conversation offered, nothing sent", hint.box && hint.hint.startsWith("Mark passages first") && hint.draft && hint.posts === 0, JSON.stringify(hint));
  check("map: nothing left of the other session's map", hint.stale.length === 0, JSON.stringify(hint.stale));
  const noMap = await fetch(`${SERVER}/api/study/sessions/${plain.id}/map`, { headers: { Authorization: `Bearer ${TOKEN}` } });
  check("map: …and no map made", noMap.status === 404, String(noMap.status));
  await mpanel.screenshot({ path: `${OUT}/map-hint.png` });
  await mpanel.close();
  await lesson.close();
}

// 18. Headings on pages like the real ones (his documentation page has tabs between a
// heading and the passage), and the map under stress: 12 headings of 15 passages, a
// passage of 5000 characters, markup in the text, errors, and an older map.
{
  const all = await api("/api/study/sessions");
  const DOCS = BASE + "docs.html";
  const docsSession = all.find((x) => x.url === DOCS);
  const bareSession = all.find((x) => x.url === BASE + "noheadings.html");
  const bigSession = all.find((x) => x.url === BASE + "bigmap.html");
  const kindsSession = all.find((x) => x.url === BASE + "headings.html");
  const dialogs = [];
  // Marks `text` (inside `sel`, in the frame `frameSel` if given) through the Mark bar and
  // gives back the saved mark.
  const markThere = async (p, sid, sel, text, frameSel = null) => {
    let target = p;
    let dx = 0;
    let dy = 0;
    if (frameSel) {
      await p.$eval(frameSel, (f) => f.scrollIntoView({ block: "center" }));
      target = await (await p.$(frameSel)).contentFrame();
      ({ x: dx, y: dy } = await p.$eval(frameSel, (f) => { const r = f.getBoundingClientRect(); return { x: r.left + f.clientLeft, y: r.top + f.clientTop }; }));
    } else {
      await p.$eval(sel, (e) => e.scrollIntoView({ block: "center" }));
    }
    await sleep(300);
    const at = await selectAndMark(target, sel, text, sel, text);
    if (at) await p.mouse.click(dx + at.x + 30, dy + at.y + at.h / 2);
    await sleep(1000);
    return (await marksOf(sid)).find((m) => m.quote === text) || null;
  };
  const headingOf = (mark) => (mark ? (mark.anchor.heading ? `${mark.anchor.heading.text} @${mark.anchor.heading.level}` : "none") : "not saved");
  const WAYS = "Different ways to send an image: When each is right @2";
  const COST = "Image token cost: Calculate before you commit @2";

  const docs = await browser.newPage();
  await docs.setViewport({ width: 1100, height: 800 });
  docs.on("console", (m) => { if (m.type() === "error") errors.push(`docs console: ${m.text()}`); });
  docs.on("dialog", (d) => { dialogs.push(d.message()); d.dismiss(); });
  await docs.goto(DOCS, { waitUntil: "load" });
  await sleep(1200);
  const got = {};
  got.top = headingOf(await markThere(docs, docsSession.id, "#top", "comes before any heading"));
  got.cost = headingOf(await markThere(docs, docsSession.id, "#cost1", "split into tiles before"));
  got.tabs = headingOf(await markThere(docs, docsSession.id, "#t1", "Base64 suits small pictures"));
  got.roleTabs = headingOf(await markThere(docs, docsSession.id, "#t2", "keeps the request small"));
  got.sideTabs = headingOf(await markThere(docs, docsSession.id, "#t3", "uploads a picture once"));
  got.list = headingOf(await markThere(docs, docsSession.id, "#li2", "Crop away what does not matter"));
  got.inHeading = headingOf(await markThere(docs, docsSession.id, "#tips", "Tips for pictures"));
  got.card = headingOf(await markThere(docs, docsSession.id, "#k2", "pictures sent many times"));
  got.bigLine = headingOf(await markThere(docs, docsSession.id, "#up1", "Send many pictures in one batch"));
  got.afterHidden = headingOf(await markThere(docs, docsSession.id, "#after", "Text of the screen shown now"));
  got.sameFrame = headingOf(await markThere(docs, docsSession.id, "#f2", "Text inside a frame", "#same"));
  got.crossFrame = headingOf(await markThere(docs, docsSession.id, "#f2", "has no heading of its own", "#cross"));
  check("headings: a passage before any heading has none (a sidebar and a cookie notice are not headings)", got.top === "none", got.top);
  check("headings: an h2 with an anchor link, a zero-width space and a pilcrow gives its plain text", got.cost === COST, got.cost);
  check("headings: a row of tabs between the heading and the passage is not the heading", got.tabs === WAYS, got.tabs);
  check("headings: …nor are ARIA tabs", got.roleTabs === WAYS, got.roleTabs);
  check("headings: …nor tabs stacked beside the passage", got.sideTabs === WAYS, got.sideTabs);
  check("headings: a passage in a list takes the heading above the list", got.list === "Tips for pictures @3", got.list);
  check("headings: a passage inside a heading takes that heading", got.inHeading === "Tips for pictures @3", got.inHeading);
  check("headings: a passage in the second of two cards side by side takes its card's heading", got.card === "Files card @3", got.card);
  check("headings: a short line in large bold type is a heading (as shown, in capitals)", got.bigLine === "BATCH REQUESTS @0", got.bigLine);
  check("headings: hidden screens and an invisible heading are passed over", got.afterHidden === "BATCH REQUESTS @0", got.afterHidden);
  check("headings: a same-site frame with none takes the heading above it", got.sameFrame === "Framed parts @2", got.sameFrame);
  check("headings: a frame of another site gets none", got.crossFrame === "none", got.crossFrame);
  await docs.screenshot({ path: `${OUT}/headings-docs.png` });

  const bare = await browser.newPage();
  await bare.setViewport({ width: 1000, height: 700 });
  await bare.goto(BASE + "noheadings.html", { waitUntil: "load" });
  await sleep(1200);
  const bare1 = headingOf(await markThere(bare, bareSession.id, "#n1", "Leaves are green because of"));
  const bare2 = headingOf(await markThere(bare, bareSession.id, "#n2", "Water climbs from the roots"));
  check("headings: a page with no headings gives none (a bold word in a sentence is not one)", bare1 === "none" && bare2 === "none", `${bare1} / ${bare2}`);
  await bare.close();

  // The same passages marked on the saved copy (printed from the tab) get the same headings.
  const dpanel = await browser.newPage();
  await dpanel.setViewport({ width: 380, height: 900 });
  dpanel.on("console", (m) => { if (m.type() === "error") errors.push(`docs panel console: ${m.text()}`); });
  dpanel.on("dialog", (d) => { dialogs.push(d.message()); d.dismiss(); });
  await dpanel.goto(`chrome-extension://${extId}/panel.html`, { waitUntil: "load" });
  await docs.bringToFront();
  await dpanel.evaluate(async (id, url) => {
    const session = await api(`/api/study/sessions/${id}`);
    const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
    await saveCopy(session, tab);
  }, docsSession.id, DOCS);
  const docsCopy = await browser.newPage();
  await docsCopy.setViewport({ width: 1000, height: 900 });
  docsCopy.on("console", (m) => { if (m.type() === "error") errors.push(`docs copy console: ${m.text()}`); });
  await docsCopy.goto(`chrome-extension://${extId}/copy.html?session=${docsSession.id}`, { waitUntil: "load" });
  await ready(docsCopy).catch(() => {});
  await sleep(800);
  // The copy's text layer holds a span per run of text: select the phrase across them.
  const onCopy = async (phrase) => {
    const found = await docsCopy.evaluate((phrase) => {
      // Spaces are left out of the search: the layer may break or join words its own way.
      const where = [];
      let text = "";
      const walker = document.createTreeWalker(document.getElementById("pages"), NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        for (let i = 0; i < n.data.length; i += 1) if (n.data[i].trim()) { where.push([n, i]); text += n.data[i]; }
      }
      const flat = phrase.replace(/\s+/g, "");
      const at = text.indexOf(flat);
      if (at < 0) return text.slice(0, 600);
      const range = document.createRange();
      range.setStart(...where[at]);
      const [endNode, endAt] = where[at + flat.length - 1];
      range.setEnd(endNode, endAt + 1);
      range.startContainer.parentElement.scrollIntoView({ block: "center" });
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
      return true;
    }, phrase);
    if (found !== true) return `not on the copy: ${found}`;
    await sleep(400);
    const at = await docsCopy.evaluate(() => {
      const host = document.querySelector("study-companion-marker");
      if (!host || getComputedStyle(host).display === "none") return null;
      const r = host.getBoundingClientRect();
      return { x: r.left, y: r.top, h: r.height };
    });
    if (at) await docsCopy.mouse.click(at.x + 30, at.y + at.h / 2);
    await sleep(1200);
    const words = phrase.split(" ");
    return headingOf((await marksOf(docsSession.id)).find((m) => m.quote.startsWith(words[0]) && m.quote.endsWith(words.at(-1)) && !m.anchor.heading?.level));
  };
  const copyCost = await onCopy("are split into");
  const copyTabs = await onCopy("made on the fly");
  check("headings: on the copy, the same heading for a passage under an h2 with an anchor link", copyCost.replace(/ @\d$/, "") === COST.replace(/ @\d$/, ""), copyCost);
  check("headings: on the copy, the tabs are not the heading either", copyTabs.replace(/ @\d$/, "") === WAYS.replace(/ @\d$/, ""), copyTabs);
  await docsCopy.close();
  await docs.close();

  // The big map, made with its page closed: marks with no heading go under "Other marks".
  const openIn = async (p, title) => {
    const home = await p.$eval("#view-home", (e) => !e.hidden).catch(() => false);
    if (!home) await p.evaluate(() => document.getElementById("back").click());
    await p.waitForSelector("#sessions li .notes-only", { timeout: 8000 });
    await p.evaluate((title) => [...document.querySelectorAll("#sessions li")].find((li) => li.querySelector("strong").textContent === title).querySelector(".notes-only").click(), title);
    await sleep(1200);
  };
  await dpanel.bringToFront();
  await openIn(dpanel, bigSession.title);
  await dpanel.evaluate(() => document.getElementById("make-map").click());
  await dpanel.waitForFunction(() => document.querySelector("#map-outline .mm-mark") && document.getElementById("map-status").hidden, { timeout: 30000, polling: 300 }).catch(() => {});
  const big = await dpanel.evaluate(() => {
    const scroller = document.querySelector(".scroller");
    const branches = [...document.querySelectorAll("#map-outline details.mm-branch")];
    return {
      branches: branches.length,
      open: branches.filter((d) => d.open).length,
      children: document.querySelectorAll("#map-outline .mm-mark").length,
      last: branches.at(-1)?.querySelector("summary strong").textContent,
      lastChild: branches.at(-1)?.querySelector(".mm-mark")?.title,
      markupHeading: branches[11]?.querySelector(".mm-heading").textContent,
      foreign: document.querySelectorAll("#map-box img, #map-box script, #map-box b, #map-box i").length,
      thumb: !document.getElementById("map-thumb").hidden,
      wide: scroller.scrollWidth - scroller.clientWidth,
      pageWide: document.documentElement.scrollWidth - innerWidth,
      status: document.getElementById("map-status").hidden ? "" : document.getElementById("map-status").textContent,
    };
  });
  check("big map: 12 headings and Other marks, the long list folded but the first three", big.branches === 13 && big.open === 3 && big.children === 182 && !big.thumb, JSON.stringify(big));
  check("big map: a passage with no heading, its page closed, goes under Other marks", big.last === "Other marks" && big.lastChild === "<img src=x onerror=alert(1)>\n\nNote: <i>note</i>", JSON.stringify(big));
  check("big map: markup in a heading and a passage is shown as text, never run", big.markupHeading === "<b>Bold</b> & <script>alert(2)</script>: markup in a heading" && big.foreign === 0, JSON.stringify(big));
  check("big map: nothing wider than the panel", big.wide <= 0 && big.pageWide <= 0, JSON.stringify(big));
  // The 5000-character passage, opened: wrapped inside the panel.
  const longOpen = await dpanel.evaluate(() => {
    const branch = document.querySelector("#map-outline details.mm-branch");
    const button = [...branch.querySelectorAll(".mm-mark")].find((b) => b.title.startsWith("Unbroken"));
    button.click();
    const quote = button.nextElementSibling.querySelector("blockquote");
    const scroller = document.querySelector(".scroller");
    return { length: quote.textContent.length, label: button.textContent.length, width: Math.round(quote.getBoundingClientRect().right), panel: innerWidth, wide: scroller.scrollWidth - scroller.clientWidth };
  });
  check("big map: a 5000-character passage opens in full, wrapped inside the panel", longOpen.length === 4998 && longOpen.label <= 41 && longOpen.width <= longOpen.panel && longOpen.wide <= 0, JSON.stringify(longOpen));
  // Its page is not open and the session has no copy: going there says so.
  const notThere = await waitFor(() => dpanel.evaluate(() => (document.getElementById("notice").hidden ? "" : document.getElementById("notice").textContent)), 30000);
  check("big map: a passage on no page says so", /^This passage is not on the page/.test(notThere), notThere);
  for (const p of await browser.pages()) if (p.url().includes("bigmap.html")) await p.close();
  await dpanel.bringToFront();
  await dpanel.screenshot({ path: `${OUT}/map-big-panel.png` });

  // The full-size tab: every passage, the long title cut, reached with the keyboard too.
  const fullBig = await browser.newPage();
  await fullBig.setViewport({ width: 1200, height: 800 });
  fullBig.on("console", (m) => { if (m.type() === "error") errors.push(`big full map console: ${m.text()}`); });
  fullBig.on("dialog", (d) => { dialogs.push(d.message()); d.dismiss(); });
  await fullBig.goto(`chrome-extension://${extId}/mindmap.html#${bigSession.id}/marks`, { waitUntil: "load" });
  await fullBig.waitForSelector("svg .mm-d2", { timeout: 8000 }).catch(() => {});
  const svgBig = await fullBig.evaluate(() => ({
    parents: document.querySelectorAll("svg .mm-d1").length,
    children: document.querySelectorAll("svg .mm-d2").length,
    central: document.querySelector("svg .mm-central text").textContent,
    centralTitle: document.querySelector("svg .mm-central title")?.textContent,
    foreign: document.querySelectorAll("svg image, svg script, svg foreignObject, svg b").length,
    wide: document.documentElement.scrollWidth - innerWidth,
  }));
  check("big map, full size: every heading and passage, nothing run", svgBig.parents === 13 && svgBig.children === 182 && svgBig.foreign === 0 && svgBig.wide <= 0, JSON.stringify(svgBig));
  check("big map, full size: a long title cut in the picture, whole on hover", svgBig.central.length <= 60 && svgBig.central.endsWith("…") && svgBig.centralTitle === bigSession.title, JSON.stringify(svgBig));
  await fullBig.screenshot({ path: `${OUT}/map-big-full.png` });
  // Zoomed in, a passage's keyword is at least as large as its type.
  await fullBig.focus("#stage");
  for (let i = 0; i < 16; i += 1) await fullBig.keyboard.press("+");
  const scale = await fullBig.evaluate(() => document.getElementById("stage").getBoundingClientRect().width / Number(document.querySelector("#stage svg").getAttribute("viewBox").split(" ")[2]));
  check("big map, full size: zooms in until the keywords are full size", scale >= 1, String(scale));
  await fullBig.keyboard.press("0");
  // With the keyboard: Tab to a passage shows it, and brings it into view.
  let focusedNode = null;
  for (let i = 0; i < 20 && !focusedNode; i += 1) {
    await fullBig.keyboard.press("Tab");
    focusedNode = await fullBig.evaluate(() => document.activeElement?.classList?.contains("mm-d2") ? document.activeElement.dataset.markId : null);
  }
  const byKey = await fullBig.evaluate(() => ({ hidden: document.getElementById("note").hidden, quote: document.getElementById("note-quote").textContent, more: document.getElementById("note-more").textContent }));
  check("big map, full size: a passage reached with Tab shows its full text and note", Boolean(focusedNode) && !byKey.hidden && byKey.quote.startsWith("Passage 1.1 ") && byKey.more === "Note: A note of mine", JSON.stringify({ focusedNode, byKey }));
  const longId = (await marksOf(bigSession.id)).find((m) => m.quote.startsWith("Unbroken")).id;
  await fullBig.evaluate((id) => {
    for (let i = 0; i < 6; i += 1) document.getElementById("zoom-in").click();
    document.querySelector(`svg .mm-d2[data-mark-id="${id}"]`).focus();
  }, longId);
  await sleep(200);
  const longNote = await fullBig.evaluate((id) => {
    const note = document.getElementById("note").getBoundingClientRect();
    const node = document.querySelector(`svg .mm-d2[data-mark-id="${id}"]`).getBoundingClientRect();
    const stage = document.getElementById("stage").getBoundingClientRect();
    return {
      quote: document.getElementById("note-quote").textContent.length, noteH: Math.round(note.height), max: Math.round(innerHeight * 0.45) + 1,
      noteW: Math.round(note.width), inView: node.left >= stage.left && node.right <= stage.right && node.top >= stage.top && node.bottom <= stage.bottom,
      wide: document.documentElement.scrollWidth - innerWidth,
    };
  }, longId);
  check("big map, full size: the 5000-character passage fits its note box (it scrolls) and is brought into view", longNote.quote === 4998 && longNote.noteH <= longNote.max && longNote.noteW <= 1200 && longNote.inView && longNote.wide <= 0, JSON.stringify(longNote));
  await fullBig.screenshot({ path: `${OUT}/map-big-note.png` });
  await fullBig.close();

  // Errors in words: the keywords could not be written; the mini PC refused the press.
  await api(`/api/study/sessions/${bigSession.id}/marks`, { method: "POST", body: JSON.stringify({ kind: "text", quote: "FAIL-KEYWORDS in this passage", color: "green", anchor: { prefix: "", suffix: "" } }) });
  await dpanel.bringToFront();
  await dpanel.evaluate(() => loadMap());
  await dpanel.waitForFunction(() => document.getElementById("make-map").textContent === "Update map (1 new)", { timeout: 8000 }).catch(() => {});
  await dpanel.evaluate(() => document.getElementById("make-map").click());
  await dpanel.waitForFunction(() => /could not be reached/.test(document.getElementById("map-status").textContent) && !document.getElementById("make-map").disabled, { timeout: 15000, polling: 300 }).catch(() => {});
  const failed = await dpanel.evaluate(() => ({ status: document.getElementById("map-status").textContent, error: document.getElementById("map-status").classList.contains("error"), button: document.getElementById("make-map").textContent, disabled: document.getElementById("make-map").disabled }));
  check("map: keywords that could not be written are said in words, and Update map is ready again",
    failed.status.includes("The model could not be reached.") && failed.status.includes("press Update map to try again") && failed.error && !failed.disabled, JSON.stringify(failed));
  await dpanel.evaluate(() => {
    const real = globalThis.fetch;
    globalThis.fetch = (url, init = {}) => (init.method === "POST" && /\/map$/.test(String(url))
      ? Promise.resolve(new Response(JSON.stringify({ detail: "The mini PC could not save the map." }), { status: 500, headers: { "Content-Type": "application/json" } }))
      : real(url, init));
    globalThis.__realFetch = real;
  });
  await dpanel.evaluate(() => document.getElementById("make-map").click());
  await sleep(800);
  const refused = await dpanel.evaluate(() => ({ notice: document.getElementById("notice").hidden ? "" : document.getElementById("notice").textContent, disabled: document.getElementById("make-map").disabled }));
  check("map: an error from the mini PC on the press is said in words", refused.notice === "The mini PC could not save the map." && !refused.disabled, JSON.stringify(refused));
  await dpanel.evaluate(() => { globalThis.fetch = globalThis.__realFetch; document.getElementById("notice").hidden = true; });

  // An older map, drawn by the model from the conversation, still shows and opens.
  await openIn(dpanel, "Heading kinds");
  const old = await dpanel.evaluate(() => ({ thumbs: document.querySelectorAll("#messages .mm-thumb svg").length, mapBox: !document.getElementById("map-box").hidden }));
  check("an older map from the conversation still shows in the panel", old.thumbs === 1 && !old.mapBox, JSON.stringify(old));
  await dpanel.evaluate(() => document.querySelector("#messages .mm-thumb").click());
  const oldFull = await waitFor(async () => (await browser.pages()).find((p) => /mindmap\.html#[0-9a-f]+\/\d+$/.test(p.url())) || null);
  if (oldFull) await oldFull.waitForSelector("svg .mm-central", { timeout: 8000 }).catch(() => {});
  const oldInfo = oldFull ? await oldFull.evaluate(() => ({ central: document.querySelector("svg .mm-central text")?.textContent, title: document.getElementById("title").textContent })) : null;
  check("…and opens full size", oldInfo?.central === "Older map" && oldInfo.title === "Older map · Heading kinds", JSON.stringify(oldInfo));
  if (oldFull) await oldFull.close();
  check("map: no alert ran anywhere", dialogs.length === 0, JSON.stringify(dialogs));
  await dpanel.close();
}

await browser.close();

// 16. What the user does: two sessions for one page; open the older one from the panel,
// draw two strokes, close the tab and the browser. In a new browser on the same profile
// (session storage and the worker's memory empty), clicking the older session shows its
// strokes on the page, and the newer one shows its own.
const TWICE = BASE + "twice.html";
const twiceSessions = (await api("/api/study/sessions")).filter((x) => x.url === TWICE);
const older = twiceSessions.find((x) => x.title === "Older visit");
const newer = twiceSessions.find((x) => x.title === "Newer visit");
const PROFILE = `/tmp/scm-profile-${Date.now()}`;
const launch = () => puppeteer.launch({
  headless: true,
  protocolTimeout: 45000,
  userDataDir: PROFILE,
  args: ["--no-sandbox", `--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});
const watchErrors = (b) => b.on("targetcreated", async (t) => {
  if (t.type() === "page") (await t.page())?.on("pageerror", (e) => errors.push(`${t.url()}: ${e.message}`));
});
const pageOf = (b, url) => waitFor(async () => (await b.pages()).find((p) => p.url() === url) || null);
// The page's ink, asked from the panel (an extension page can run scripts in tabs).
const inkVia = (p, url) => p.evaluate(async (url) => {
  const tab = (await chrome.tabs.query({})).find((t) => t.url === url);
  if (!tab) return null;
  const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [0] }, func: () => globalThis.__studyCompanionInk?.state() || null });
  return r ? r.result : null;
}, url);
const openFromPanel = async (p, title) => {
  await p.bringToFront();
  const atHome = await p.$eval("#view-home", (e) => !e.hidden).catch(() => false);
  if (!atHome) await p.evaluate(() => document.getElementById("back").click());
  await p.waitForSelector("#sessions li .open", { timeout: 8000 });
  await p.evaluate((title) => [...document.querySelectorAll("#sessions li")].find((li) => li.querySelector("strong").textContent === title).querySelector(".open").click(), title);
};

let b1 = await launch();
watchErrors(b1);
const sw1 = await (await b1.waitForTarget((t) => t.type() === "service_worker" && t.url().endsWith("background.js"), { timeout: 20000 })).worker();
await sw1.evaluate((server, token) => chrome.storage.local.set({ config: { server, token } }), SERVER, TOKEN);
let panel1 = await b1.newPage();
await panel1.goto(`chrome-extension://${extId}/panel.html`, { waitUntil: "load" });
await openFromPanel(panel1, "Older visit");
let twice = await pageOf(b1, TWICE);
await twice.setViewport({ width: 1000, height: 800 });
await drawOnPage(twice);
for (const sel of ["#t1", "#t3"]) {
  const box = await rectOf(twice, sel);
  await draw(twice, zigzag(box.left + 80, box.top + 6));
  await sleep(300);
}
await waitFor(async () => (await inkOf(older.id)).length === 2);
ink = await inkVia(panel1, TWICE);
check("strokes drawn after opening the older session go to it", (await inkOf(older.id)).length === 2 && (await inkOf(newer.id)).length === 0 && ink?.sessionId === older.id,
  JSON.stringify({ older: (await inkOf(older.id)).length, newer: (await inkOf(newer.id)).length, on: ink?.sessionId === older.id }));
const drawnAt = Object.fromEntries(ink.strokes.map((st) => [st.id, st]));
// The newer session changes meanwhile (another computer), so it is the most recent again.
await api(`/api/study/sessions/${newer.id}/marks`, { method: "POST", body: JSON.stringify({ kind: "text", quote: "Ribosomes", anchor: { prefix: "", suffix: " read" }, color: "yellow" }) });
await twice.close();
await b1.close();

const b2 = await launch();
watchErrors(b2);
const panel2 = await b2.newPage();
await panel2.goto(`chrome-extension://${extId}/panel.html`, { waitUntil: "load" });
const remembered = await panel2.evaluate(async () => Object.keys(await chrome.storage.session.get(null)));
check("a new browser remembers nothing in session storage", !remembered.includes("preferred"), JSON.stringify(remembered));
await openFromPanel(panel2, "Older visit");
twice = await pageOf(b2, TWICE);
if (twice) await twice.setViewport({ width: 1000, height: 800 }); // as in the first browser
await sleep(500);
ink = await waitFor(async () => { const st = await inkVia(panel2, TWICE); return st?.strokes.length ? st : null; }, 10000) || await inkVia(panel2, TWICE);
check("after a browser restart, clicking the older session shows its strokes on the page", ink?.sessionId === older.id && ink.strokes.length === 2 &&
  ink.strokes.every((st) => drawnAt[st.id] && near(st.x, drawnAt[st.id].x, 1) && near(st.y, drawnAt[st.id].y, 1) && !st.approx),
  JSON.stringify({ session: ink?.sessionId === older.id ? "older" : ink?.sessionId === newer.id ? "newer" : ink?.sessionId, strokes: ink?.strokes }));
if (twice) await twice.screenshot({ path: `${OUT}/restart.png` });
await openFromPanel(panel2, "Newer visit");
ink = await waitFor(async () => { const st = await inkVia(panel2, TWICE); return st?.sessionId === newer.id ? st : null; }) || await inkVia(panel2, TWICE);
check("…and the newer session shows its own (none)", ink?.sessionId === newer.id && ink.strokes.length === 0, JSON.stringify({ session: ink?.sessionId, strokes: ink?.strokes?.length }));
await openFromPanel(panel2, "Older visit");
ink = await waitFor(async () => { const st = await inkVia(panel2, TWICE); return st?.sessionId === older.id && st.strokes.length === 2 ? st : null; }) || await inkVia(panel2, TWICE);
check("…and the older one again its two strokes", ink?.sessionId === older.id && ink.strokes.length === 2, JSON.stringify({ strokes: ink?.strokes?.length }));
// A page with one session, drawn on in the first browser of this run: its session in the
// panel opens it with every stroke.
const penStored = (await inkOf(penSession.id)).filter((m) => (m.anchor.surface || "page") === "page").map((m) => m.id).sort();
await openFromPanel(panel2, "Pen edge cases");
const pen2 = await pageOf(b2, PEN);
if (pen2) await pen2.setViewport({ width: 1000, height: 800 });
ink = await waitFor(async () => { const st = await inkVia(panel2, PEN); return st?.strokes.length === penStored.length ? st : null; }, 10000) || await inkVia(panel2, PEN);
check("after a browser restart, a page's only session shows all its strokes", ink?.sessionId === penSession.id && penStored.length === 18 &&
  JSON.stringify(ink.strokes.map((st) => st.id).sort()) === JSON.stringify(penStored) && ink.strokes.every((st) => st.x != null && !st.hidden),
  JSON.stringify({ stored: penStored.length, shown: ink?.strokes?.length }));
await b2.close();

check("no page or console errors", errors.length === 0, errors.join(" || "));
const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
