// Headless Chrome check of marks (extension/marks.js, background.js, the panel's list)
// against a throwaway server with seeded sessions. Started by run.sh, inside Docker.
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

// ink on the copy: tied to the sheet, kept apart from the live page's ink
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
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk?.state());
check("the copy shows only its own ink", copyInk.strokes.length === 1, JSON.stringify(copyInk.strokes.map((st) => st.id)));
ink = await inkState(ARTICLE);
check("the live page does not show the copy's ink", ink?.strokes.length === 4, String(ink?.strokes.length));
await viewer.keyboard.press("Escape");
await viewer.click("#zoom-in");
await viewer.click("#zoom-in");
await sleep(1200);
const sheet2 = await rectOf(viewer, "#page-1");
copyInk = await viewer.evaluate(() => globalThis.__studyCompanionInk?.state());
placed = copyInk.strokes[0];
const grow = sheet2.width / sheet.width;
check("zoom: the copy's stroke grows with its sheet, in place", grow > 1.1 && placed && near(placed.s, grow, 0.01) && near(placed.x, sheet2.left + sheet2.sx + 100 * grow) && near(placed.y, sheet2.top + sheet2.sy + 150 * grow), JSON.stringify({ grow, placed, sheet2 }));
await viewer.screenshot({ path: `${OUT}/copy-ink.png` });
await sleep(500);
const inkTitles = await panel.$$eval("#ink-list .drawing .mark-quote", (l) => l.map((e) => e.textContent));
check("the panel says which drawing is on the copy", inkTitles.some((t) => t.includes("on the saved copy")) && inkTitles.some((t) => t.includes("on the page")), JSON.stringify(inkTitles));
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

check("no page or console errors", errors.length === 0, errors.join(" || "));
await browser.close();
const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
