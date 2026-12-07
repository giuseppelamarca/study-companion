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
await panel.evaluate((title) => [...document.querySelectorAll("#sessions .open")].find((b) => b.textContent.includes(title)).click(), "Photosynthesis");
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
await panel.screenshot({ path: `${OUT}/panel.png` });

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

check("no page or console errors", errors.length === 0, errors.join(" || "));
await browser.close();
const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
