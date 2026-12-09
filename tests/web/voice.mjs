// Headless Chrome check of the stories' recorded voice on the words page (sound.js), started
// by voice.sh inside Docker with no network. There is no server: every request the page
// makes is answered here, the page and its files from the checkout's static folder (with the
// server's own Content-Security-Policy), the /api/ routes with one seeded word and one
// grammar lesson, and /api/voice and the recording by a stub each check sets up. The
// device voice is a fake speechSynthesis that writes down what it was asked to say, and
// the Web Audio buffer sources write down what they played. Long waits run on a fast clock.
import { readFileSync } from "node:fs";
import puppeteer, { KnownDevices } from "puppeteer";

const ORIGIN = "http://slowka.test"; // a host name, not localhost: not a secure context, as on the iPad
const STATIC = "/home/pptruser/static";
// Read from web.py's PAGE_CSP (voice.sh mounts it): the recording must load under the real policy.
const PAGE_CSP = (() => {
  const source = readFileSync("/home/pptruser/web.py", "utf8");
  const block = source.match(/^PAGE_CSP = \(\n([\s\S]*?)\n\)/m);
  if (!block) throw new Error("PAGE_CSP not found in web.py");
  return [...block[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]).join("");
})();
const TYPES = { html: "text/html; charset=utf-8", css: "text/css; charset=utf-8", js: "text/javascript; charset=utf-8", svg: "image/svg+xml" };
const RECORDING_TEXT = "Recording the voice… (first time only)";

const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// A tiny real WAV: 0.3 s of a 440 Hz tone, 24 kHz, mono, 16-bit, like Gemini's.
function wav(seconds = 0.3, rate = 24000) {
  const samples = Math.round(seconds * rate);
  const b = Buffer.alloc(44 + samples * 2);
  b.write("RIFF", 0); b.writeUInt32LE(36 + samples * 2, 4); b.write("WAVE", 8);
  b.write("fmt ", 12); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22);
  b.writeUInt32LE(rate, 24); b.writeUInt32LE(rate * 2, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34);
  b.write("data", 36); b.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < samples; i++) b.writeInt16LE(Math.round(Math.sin((2 * Math.PI * 440 * i) / rate) * 8000), 44 + i * 2);
  return b;
}
const WAV = wav();

// A recording like the server's: each keyword, the Polish word, then the story, as tone
// bursts between silences (the page does not measure it: the server's clips say where).
function bursts(parts, total, rate = 24000) {
  const b = wav(total, rate);
  for (let i = 0; i < Math.round(total * rate); i++) {
    const t = i / rate;
    const on = parts.some(([from, to]) => t >= from && t < to);
    b.writeInt16LE(on ? Math.round(Math.sin((2 * Math.PI * 330 * i) / rate) * 9000) : 0, 44 + i * 2);
  }
  return b;
}
const RECORDING = bursts([[0.2, 0.6], [1.2, 1.7], [2.4, 3.0], [3.8, 6.0]], 6);
const CLIPS = { keywords: [[0.17, 0.68], [1.17, 1.78]], word: [2.37, 3.08], story_at: 3.77 };
const SOUNDTRACK = { ambience: "none", effects: [], keywords_at: [0.8, 1.6], word_at: 2.6 };
const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#fc0"/></svg>';

// ---------- the seeded data ----------
const d = new Date();
const TODAY = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const STORY = "Un PIES enorme ruba il PESCE dal banco del mercato!";
function wordCard(extra = {}) {
  return {
    id: 7, polish: "pies", translation: "cane", part_of_speech: "noun",
    sound_parts: [{ part: "pies", keyword: "PESCE" }], sound_alike: "pesce", sound_alike_language: "Italian",
    scene: STORY, story_language: "Italian", example_pl: "Mój pies śpi.", example_translation: "Il mio cane dorme.",
    image_url: null, image_alt: null, soundtrack: null, last_mark: null, due_on: null, added_on: TODAY, voice_url: null,
    ...extra,
  };
}
function lesson(extra = {}) {
  return {
    id: "narzednik-singolare", title: "Lo strumentale", level: "A1", summary: "Con chi, con che cosa.",
    explanation: "Si usa dopo z.", tables: [], chain: [{ part: "-em", keyword: "EMMA", stands_for: "maschile" }],
    story: "EMMA arriva con un cane e grida!", examples: [{ pl: "Idę z psem.", it: "Vado con il cane.", highlight: "psem" }],
    pitfalls: [], image_url: null, image_alt: null, soundtrack: null, last_mark: null, due_on: null, voice_url: null,
    ...extra,
  };
}

// What the stub server answers; each check sets these.
let card = wordCard();
let moreCards = []; // further word cards after `card`
let grammarLesson = lesson();
let voice = () => ({ state: "off", url: null, message: "" }); // (method, body|query) -> answer | "fail" | { delay, answer }
let audioBody = () => WAV;
let audioDelay = 0;
const voiceCalls = [];
const mediaCalls = [];

async function answer(request) {
  const url = new URL(request.url());
  const json = (data, status = 200) => request.respond({ status, contentType: "application/json", body: JSON.stringify(data) });
  if (url.protocol === "about:") return request.continue();
  if (url.origin !== ORIGIN) return request.abort();
  const path = url.pathname;
  if (path === "/") {
    return request.respond({ status: 200, contentType: TYPES.html, headers: { "Content-Security-Policy": PAGE_CSP }, body: readFileSync(`${STATIC}/words.html`) });
  }
  if (path.startsWith("/static/")) {
    const name = path.slice(8);
    if (!/^[\w.-]+$/.test(name)) return request.respond({ status: 404, body: "" });
    try {
      return request.respond({ status: 200, contentType: TYPES[name.split(".").pop()] || "application/octet-stream", body: readFileSync(`${STATIC}/${name}`) });
    } catch {
      return request.respond({ status: 404, body: "" });
    }
  }
  if (path.startsWith("/api/polish/day/")) return json({ today: TODAY, day: TODAY, previous: null, next: null, cards: [card, ...moreCards] });
  if (path === "/api/polish/review") return json([]);
  if (path === "/api/polish/settings") return json({ min: 1, max: 20, words_per_day: 3, level: "A1", levels: [{ code: "A1", description: "Beginner" }] });
  if (path === "/api/health") return json({ spent_today_usd: 0, daily_budget_usd: 1, token_required: true });
  if (path === "/api/polish/run") return json({ state: "idle", message: "" });
  if (path === "/api/grammar") return json({ language: "Italian", today: TODAY, sections: [{ id: "casi", title: "I casi", intro: "Intro.", lessons: [grammarLesson] }] });
  if (path === "/api/grammar/draw") return json({ state: "idle" });
  if (path === "/api/voice") {
    const method = request.method();
    const input = method === "POST" ? JSON.parse(request.postData() || "{}") : Object.fromEntries(url.searchParams);
    voiceCalls.push({ method, input, headers: request.headers(), at: Date.now() });
    let reply = voice(method, input);
    if (reply && reply.delay) {
      await sleep(reply.delay);
      reply = reply.answer;
    }
    if (reply === "fail") return json({ detail: "boom" }, 500);
    return json(reply);
  }
  if (path.startsWith("/media/word/")) return request.respond({ status: 200, contentType: TYPES.svg, body: SVG });
  if (path.startsWith("/media/voice/")) {
    mediaCalls.push(path);
    if (audioDelay) await sleep(audioDelay);
    return request.respond({ status: 200, contentType: "audio/wav", headers: { "Cache-Control": "private, max-age=31536000, immutable" }, body: audioBody() });
  }
  return request.respond({ status: 404, contentType: "application/json", body: '{"detail":"Not Found"}' });
}

// ---------- the browser ----------
const browser = await puppeteer.launch({ headless: true, protocolTimeout: 45000, args: ["--no-sandbox"] });
const page = await browser.newPage();
await page.emulate(KnownDevices["iPad Pro 11"]);
const errors = [];
page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
// While the <audio> fallback is checked, the page policy (no media-src) may refuse it: that
// is written down apart, not counted as an error.
let elementCheck = false;
const mediaRefused = [];
page.on("console", (m) => {
  if (m.type() !== "error" || /Failed to load resource/.test(m.text())) return;
  if (elementCheck && /media-src|Refused to load media/i.test(m.text())) mediaRefused.push(m.text());
  else errors.push(`console: ${m.text()}`);
});
await page.exposeFunction("reportViolation", (text) => {
  if (elementCheck && /^media-src/.test(text)) mediaRefused.push(text);
  else errors.push(`CSP: ${text}`);
});
await page.setRequestInterception(true);
page.on("request", (request) => answer(request).catch((e) => errors.push(`stub: ${e.message}`)));

await page.evaluateOnNewDocument(() => {
  document.addEventListener("securitypolicyviolation", (e) => globalThis.reportViolation(`${e.violatedDirective} ${e.blockedURI}`));
  // A clock that can run fast (window.__speed), for the 75 s wait. Continuous: changing the
  // speed never makes time jump back.
  const realNow = Date.now.bind(Date);
  const realTimeout = window.setTimeout.bind(window);
  let base = realNow();
  let virtual = base;
  window.__speed = 1;
  Date.now = () => {
    const now = realNow();
    virtual += (now - base) * window.__speed;
    base = now;
    return Math.round(virtual);
  };
  window.setTimeout = (fn, ms = 0, ...args) => realTimeout(fn, Math.max(0, ms / window.__speed), ...args);
  // The device voice, faked: it writes down every utterance and "speaks" each in 30 ms.
  window.__spoken = [];
  let queue = [];
  let speaking = false;
  const next = () => {
    if (speaking || !queue.length) return;
    speaking = true;
    const u = queue[0];
    realTimeout(() => {
      if (queue[0] !== u) return;
      queue.shift();
      speaking = false;
      if (u.onend) u.onend(new Event("end"));
      next();
    }, 30);
  };
  const fake = {
    speak(u) {
      if (u.text.trim()) window.__spoken.push(u.text);
      queue.push(u);
      next();
    },
    cancel() {
      const dropped = queue;
      queue = [];
      speaking = false;
      for (const u of dropped) if (u.onerror) u.onerror(new Event("error"));
    },
    getVoices: () => [],
    speaking: false,
    pending: false,
  };
  Object.defineProperty(window, "speechSynthesis", { value: fake, configurable: true });
  if (!window.SpeechSynthesisUtterance) {
    window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  }
  // What the Web Audio context played: the recording is the only buffer source longer
  // than the noise of the cartoons, and the cartoons do not play in these checks.
  window.__played = [];
  window.__starts = []; // every start's arguments, and `when` as seconds from now
  window.__stopped = 0;
  const start = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (...args) {
    window.__played.push(this.buffer ? Math.round(this.buffer.duration * 100) / 100 : null);
    window.__starts.push({ args, lead: args.length ? args[0] - this.context.currentTime : null });
    return start.apply(this, args);
  };
  const stopSource = AudioBufferSourceNode.prototype.stop;
  AudioBufferSourceNode.prototype.stop = function (...args) {
    if (this.buffer && this.buffer.duration > 1) window.__stopped += 1; // the long test recording
    return stopSource.apply(this, args);
  };
  // window.__suspend = true: the context stays suspended and will not resume, as on an iPad
  // where the tap's unlock was lost.
  window.__suspend = false;
  const stateOf = Object.getOwnPropertyDescriptor(BaseAudioContext.prototype, "state").get;
  Object.defineProperty(BaseAudioContext.prototype, "state", {
    configurable: true,
    get() { return window.__suspend ? "suspended" : stateOf.call(this); },
  });
  const resume = AudioContext.prototype.resume;
  AudioContext.prototype.resume = function () { return window.__suspend ? new Promise(() => {}) : resume.call(this); };
  window.__audioElements = 0;
  window.__audioSources = [];
  const RealAudio = window.Audio;
  window.Audio = function (...args) {
    window.__audioElements += 1;
    window.__audioSources.push(String(args[0]));
    return new RealAudio(...args);
  };
});

const state = () =>
  page.evaluate(() => ({
    played: window.__played,
    spoken: window.__spoken,
    audioElements: window.__audioElements,
    notice: document.querySelector("#notice").hidden ? "" : document.querySelector("#notice").textContent,
  }));
const statusOf = (scope) =>
  page.$eval(`${scope} .voice-status`, (p) => ({ text: p.textContent, live: p.getAttribute("aria-live"), height: p.getBoundingClientRect().height }));
const readingOf = (scope) => page.$eval(`${scope} .story`, (s) => s.classList.contains("reading"));
async function until(fn, ms = 5000) {
  const end = Date.now() + ms;
  for (;;) {
    const value = await fn();
    if (value || Date.now() > end) return value;
    await sleep(50);
  }
}
async function openWords(setup = {}) {
  card = wordCard(setup.card);
  moreCards = (setup.more || []).map((extra) => wordCard(extra));
  voice = setup.voice || (() => ({ state: "off", url: null, message: "" }));
  audioBody = setup.audio || (() => WAV);
  audioDelay = setup.audioDelay || 0;
  voiceCalls.length = 0;
  mediaCalls.length = 0;
  await page.goto("about:blank");
  await page.goto(`${ORIGIN}/#${TODAY}`, { waitUntil: "load" });
  await page.waitForSelector("#cards .card .story-toggle");
}
const toggle = (scope = "#cards .card") => page.tap(`${scope} .story-toggle`);
const spokeTheStory = (s) => s.spoken.some((t) => t.includes("enorme")) && s.spoken.includes("Mój pies śpi.") && s.spoken.includes("Il mio cane dorme.");

// ---------- 1. a card with its recording: played at once, nothing asked, nothing said ----------
await openWords({ card: { voice_url: "/media/voice/word-7-abc.wav" } });
{
  const before = await statusOf("#cards .card");
  check("the status line is polite and takes no room when empty", before.live === "polite" && before.text === "" && before.height <= 1, JSON.stringify(before));
  await toggle();
  const s = await until(async () => { const x = await state(); return x.played.length ? x : null; }, 5000) || (await state());
  check("voice_url: the recording plays through Web Audio", s.played.length === 1 && s.played[0] === 0.3, JSON.stringify(s));
  check("voice_url: no request to /api/voice", voiceCalls.length === 0, JSON.stringify(voiceCalls));
  check("voice_url: the device voice says nothing", s.spoken.length === 0, JSON.stringify(s.spoken));
  check("voice_url: no <audio> element", s.audioElements === 0);
  const ended = await until(async () => !(await readingOf("#cards .card")), 3000);
  check("voice_url: the story stops being marked as read when the recording ends", ended);
}

// ---------- 2. no recording yet: asks, shows the status line, polls, plays on ready ----------
{
  let gets = 0;
  await openWords({
    voice: (method) => {
      // The first answer is slow, so the open story can be measured before the line fills.
      if (method === "POST") return { delay: 800, answer: { state: "recording", url: null, message: "" } };
      gets += 1;
      return gets < 2 ? { state: "recording", url: null, message: "" } : { state: "ready", url: "/media/voice/word-7-new.wav", message: "" };
    },
  });
  await toggle();
  await sleep(300);
  const marksTop = () => page.$eval("#cards .card .marks", (m) => m.getBoundingClientRect().top);
  const layoutBefore = await marksTop(); // the story is open, its status line still empty
  const emptyBefore = (await statusOf("#cards .card")).text === "";
  const shown = await until(async () => (await statusOf("#cards .card")).text === RECORDING_TEXT, 3000);
  const status = await statusOf("#cards .card");
  check("asks with POST /api/voice {kind: word, id}", voiceCalls[0]?.method === "POST" && voiceCalls[0].input.kind === "word" && voiceCalls[0].input.id === 7 &&
    voiceCalls[0].headers["x-companion"] === "1", JSON.stringify(voiceCalls[0]));
  check("recording: the status line says so", shown && status.text === RECORDING_TEXT, JSON.stringify(status));
  const shift = (await marksTop()) - layoutBefore;
  check("the status line moves the layout by one small line at most", emptyBefore && shift > 0 && shift <= 20, `${shift}px (line ${status.height}px)`);
  const s = await until(async () => { const x = await state(); return x.played.length ? x : null; }, 8000) || (await state());
  const gaps = voiceCalls.slice(1).map((c, i) => c.at - voiceCalls[i].at);
  check("recording: polls GET /api/voice about every 2 s until ready", voiceCalls.filter((c) => c.method === "GET").length === 2 &&
    voiceCalls[1].input.kind === "word" && voiceCalls[1].input.id === "7" && gaps.every((g) => g >= 1800 && g < 3500), JSON.stringify(gaps));
  check("ready: the recording plays", s.played.length === 1 && mediaCalls.includes("/media/voice/word-7-new.wav"), JSON.stringify({ s, mediaCalls }));
  check("ready: the status line is gone and nothing was said", (await statusOf("#cards .card")).text === "" && s.spoken.length === 0, JSON.stringify(s.spoken));
  await page.screenshot({ path: "/home/pptruser/out/voice-played.png" }).catch(() => {});
  // Closed and opened again: the url was kept on the card, no new question.
  await until(async () => !(await readingOf("#cards .card")), 3000);
  await toggle();
  await toggle();
  const again = await until(async () => { const x = await state(); return x.played.length === 2 ? x : null; }, 5000) || (await state());
  check("the second time is instant: the url was kept on the card", again.played.length === 2 && voiceCalls.length === 3, JSON.stringify({ played: again.played, calls: voiceCalls.length }));
}

// ---------- 3. off: the device voice, as before, and no more questions this page load ----------
await openWords({ voice: () => ({ state: "off", url: null, message: "" }) });
{
  await toggle();
  const s = await until(async () => { const x = await state(); return spokeTheStory(x) ? x : null; }, 3000) || (await state());
  check("off: the device voice reads the story, the example and its translation", spokeTheStory(s), JSON.stringify(s.spoken));
  check("off: no notice, no recording, no status line", s.notice === "" && s.played.length === 0 && (await statusOf("#cards .card")).text === "", JSON.stringify(s));
  const ended = await until(async () => !(await readingOf("#cards .card")), 3000);
  check("off: onDone runs when the device voice ends", ended);
  await toggle();
  await toggle();
  await sleep(300);
  check("off is remembered: no second POST", voiceCalls.length === 1, JSON.stringify(voiceCalls.map((c) => c.method)));
}

// ---------- 4. limit and error: the device voice, the message once per page load ----------
for (const kind of ["limit", "error"]) {
  const message = kind === "limit" ? "Today's voices are all used up: back tomorrow." : "The voice could not be recorded.";
  await openWords({ voice: () => ({ state: kind, url: null, message }) });
  await toggle();
  const s = await until(async () => { const x = await state(); return spokeTheStory(x) ? x : null; }, 3000) || (await state());
  check(`${kind}: the device voice reads the story`, spokeTheStory(s), JSON.stringify(s.spoken));
  check(`${kind}: the message is shown in the page's notice`, s.notice === message, s.notice);
  await page.evaluate(() => { document.querySelector("#notice").hidden = true; document.querySelector("#notice").textContent = ""; });
  await toggle();
  await toggle();
  await until(async () => voiceCalls.length === 2, 2000);
  await sleep(300);
  const t = await state();
  check(`${kind}: asked again, the message not shown a second time`, voiceCalls.length === 2 && t.notice === "", JSON.stringify({ calls: voiceCalls.length, notice: t.notice }));
}

// ---------- 5. failures: the device voice ----------
for (const [name, setup] of [
  ["a server error", { voice: () => "fail" }],
  ["a bad answer", { voice: () => ({ nonsense: true }) }],
  ["an undecodable recording", { card: { voice_url: "/media/voice/word-7-bad.wav" }, audio: () => Buffer.from("not audio at all") }],
  ["ready with an undecodable file", { voice: () => ({ state: "ready", url: "/media/voice/word-7-bad.wav", message: "" }), audio: () => Buffer.from("nope") }],
]) {
  await openWords(setup);
  await toggle();
  const s = await until(async () => { const x = await state(); return spokeTheStory(x) ? x : null; }, 4000) || (await state());
  check(`${name}: the device voice reads the story`, spokeTheStory(s) && s.played.length === 0 && s.notice === "", JSON.stringify(s));
}

// ---------- 6. the 75 s wait runs out (fast clock): the device voice ----------
await openWords({ voice: () => ({ state: "recording", url: null, message: "" }) });
{
  await page.evaluate(() => { window.__speed = 50; });
  await toggle();
  const s = await until(async () => { const x = await state(); return spokeTheStory(x) ? x : null; }, 6000) || (await state());
  const gets = voiceCalls.filter((c) => c.method === "GET").length;
  check("timeout: the device voice after about 75 s of polling", spokeTheStory(s) && gets >= 30 && gets <= 40, `${gets} polls`);
  check("timeout: the status line is gone", (await statusOf("#cards .card")).text === "");
  await page.evaluate(() => { window.__speed = 1; });
}

// ---------- 7. a late recording never plays after stop ----------
const late = { voice: (method) => (method === "POST" ? { delay: 1200, answer: { state: "ready", url: "/media/voice/word-7-late.wav", message: "" } } : { state: "none", url: null, message: "" }) };
await openWords(late);
{
  await toggle();
  await sleep(300);
  await toggle(); // closed while the answer is on its way
  await sleep(2000);
  const s = await state();
  check("closed while asking: the late recording never plays, nothing is said", s.played.length === 0 && s.spoken.length === 0 && mediaCalls.length === 0, JSON.stringify({ s, mediaCalls }));
  check("closed while asking: no status line, no reading mark", (await statusOf("#cards .card")).text === "" && !(await readingOf("#cards .card")));
}
await openWords({
  voice: (method) => (method === "POST" ? { state: "recording", url: null, message: "" } : { state: "ready", url: "/media/voice/word-7-late.wav", message: "" }),
});
{
  await toggle();
  await until(async () => (await statusOf("#cards .card")).text === RECORDING_TEXT, 2000);
  await toggle(); // closed during the 2 s wait
  await sleep(3000);
  const s = await state();
  check("closed while polling: no more polls, nothing plays", voiceCalls.length === 1 && s.played.length === 0 && s.spoken.length === 0, JSON.stringify({ calls: voiceCalls.length, s }));
}
await openWords(late);
{
  await toggle();
  await sleep(300);
  await page.evaluate(() => { location.hash = "g"; }); // another tab
  await page.waitForSelector("#g-lessons .lesson");
  await sleep(2000);
  const s = await state();
  check("tab switched while asking: the late recording never plays", s.played.length === 0 && s.spoken.length === 0, JSON.stringify(s));
}
{
  await openWords({ voice: (method) => (method === "POST" ? { delay: 600, answer: { state: "ready", url: "/media/voice/word-7-a.wav", message: "" } } : null) });
  await toggle();
  await sleep(100);
  await toggle(); // closed
  await toggle(); // opened again: a new reading asks again, and only it plays
  const s = await until(async () => { const x = await state(); return x.played.length ? x : null; }, 4000) || (await state());
  await sleep(1000);
  const t = await state();
  check("reopened while the first answer was on its way: the recording plays once", t.played.length === 1 && s.spoken.length === 0, JSON.stringify(t));
}

// ---------- 8. the grammar tab ----------
card = wordCard();
grammarLesson = lesson({ voice_url: "/media/voice/grammar-narzednik-singolare-abc.wav" });
voiceCalls.length = 0;
await page.goto("about:blank");
await page.goto(`${ORIGIN}/#g/casi`, { waitUntil: "load" });
await page.waitForSelector("#g-lessons .lesson .story-toggle");
{
  await toggle("#g-lessons .lesson");
  const s = await until(async () => { const x = await state(); return x.played.length ? x : null; }, 4000) || (await state());
  check("grammar with voice_url: the recording plays, nothing asked", s.played.length === 1 && voiceCalls.length === 0 && s.spoken.length === 0, JSON.stringify(s));
}
grammarLesson = lesson();
voice = (method) => (method === "POST" ? { state: "ready", url: "/media/voice/grammar-narzednik-singolare-new.wav", message: "" } : null);
await page.goto("about:blank");
await page.goto(`${ORIGIN}/#g/casi`, { waitUntil: "load" });
await page.waitForSelector("#g-lessons .lesson .story-toggle");
{
  voiceCalls.length = 0;
  await toggle("#g-lessons .lesson");
  const s = await until(async () => { const x = await state(); return x.played.length ? x : null; }, 4000) || (await state());
  check("grammar without voice_url: asks {kind: grammar, id: the lesson id} and plays", voiceCalls[0]?.input.kind === "grammar" &&
    voiceCalls[0].input.id === "narzednik-singolare" && s.played.length === 1, JSON.stringify({ calls: voiceCalls, s }));
}
voice = () => ({ state: "off", url: null, message: "" });
await page.goto("about:blank");
await page.goto(`${ORIGIN}/#g/casi`, { waitUntil: "load" });
await page.waitForSelector("#g-lessons .lesson .story-toggle");
{
  await toggle("#g-lessons .lesson");
  const s = await until(async () => { const x = await state(); return x.spoken.includes("Vado con il cane.") ? x : null; }, 3000) || (await state());
  check("grammar off: the device voice reads the story and the first example", s.spoken.some((t) => t.includes("arriva")) && s.spoken.includes("Idę z psem.") && s.spoken.includes("Vado con il cane."), JSON.stringify(s.spoken));
}

// ---------- 9. the context cannot run: an <audio> element, else the device voice ----------
await openWords({ card: { voice_url: "/media/voice/word-7-abc.wav", voice_clips: CLIPS }, audio: () => RECORDING });
{
  elementCheck = true;
  await page.evaluate(() => { window.__suspend = true; });
  await toggle();
  const s = await until(async () => { const x = await state(); return spokeTheStory(x) || mediaCalls.length ? x : null; }, 6000) || (await state());
  await sleep(500);
  const t = await state();
  const how = mediaCalls.length && !t.spoken.length ? "played by <audio>" : spokeTheStory(t) ? "device voice" : "nothing";
  check("suspended context: an <audio> element is tried, then the device voice if it fails", t.audioElements === 1 && t.played.length === 0 && how !== "nothing",
    `${how}; ${JSON.stringify(s)}`);
  const sources = await page.evaluate(() => window.__audioSources);
  check("suspended context: the <audio> element starts at the story (story_at)", sources.length === 1 && sources[0].endsWith("#t=3.77"), JSON.stringify(sources));
  check("suspended context: the page policy lets the <audio> element load the recording", mediaRefused.length === 0 && mediaCalls.length >= 1,
    JSON.stringify({ mediaRefused, mediaCalls }));
  await page.evaluate(() => { window.__suspend = false; });
  elementCheck = false;
}

// ---------- 10. sound switched off: nothing asked, nothing played ----------
await openWords({ card: { voice_url: "/media/voice/word-7-abc.wav" } });
{
  await page.tap("#sound");
  await toggle();
  await sleep(500);
  const s = await state();
  check("sound off: nothing asked, played or said", voiceCalls.length === 0 && s.played.length === 0 && s.spoken.length === 0, JSON.stringify(s));
  await page.tap("#sound");
}

// ---------- 11. a word spoken on its own stops the story, recorded or still being made ----------
await openWords({ card: { voice_url: "/media/voice/word-7-long.wav" }, audio: () => wav(4) });
{
  await toggle();
  await until(async () => (await state()).played.length === 1, 5000);
  await sleep(200);
  await page.evaluate(() => window.Slowka.speak("pies"));
  await sleep(300);
  const s = await page.evaluate(() => ({ stopped: window.__stopped, spoken: window.__spoken }));
  check("pronunciation over a recording: the recording stops and the word is said", s.stopped === 1 && s.spoken.includes("pies") && !(await readingOf("#cards .card")),
    JSON.stringify(s));
}
await openWords({
  voice: (method) => (method === "POST" ? { state: "recording", url: null, message: "" } : { state: "ready", url: "/media/voice/word-7-late.wav", message: "" }),
});
{
  await toggle();
  await until(async () => (await statusOf("#cards .card")).text === RECORDING_TEXT, 2000);
  await page.evaluate(() => window.Slowka.speak("pies"));
  await sleep(3000);
  const s = await state();
  check("pronunciation during the wait: no more polls, the recording never starts", voiceCalls.length === 1 && s.played.length === 0 &&
    (await statusOf("#cards .card")).text === "" && !(await readingOf("#cards .card")), JSON.stringify({ calls: voiceCalls.length, s }));
}


// ---------- 12. the cartoon with sound: the recorded keywords and word, one file for all ----------
const cartoonCard = (extra = {}) => ({
  image_url: "/media/word/7.svg", image_alt: "A dog and a fish", soundtrack: SOUNDTRACK,
  sound_parts: [{ part: "pi", keyword: "PESCE" }, { part: "es", keyword: "ESSE" }], ...extra,
});
const starts = () => page.evaluate(() => window.__starts);
const near = (a, b, eps = 1e-6) => typeof a === "number" && Math.abs(a - b) < eps;
const tapCartoon = () => page.tap("#cards .card .replay");
const startsAtLeast = async (n, ms = 4000) => (await until(async () => { const x = await starts(); return x.length >= n ? x : null; }, ms)) || (await starts());
const reset = () => page.evaluate(() => { window.__starts = []; window.__spoken = []; });
const DEVICE_WORDS = ["Pesce", "Esse", "pies"];
const saidByDevice = (s) => DEVICE_WORDS.every((w) => s.spoken.includes(w));
// The last three starts are the two keywords and the word, each at its beat (keywords_at,
// word_at: their distances are exact on the context's clock) with its offset and duration.
function scheduled(list) {
  if (list.length < 3) return false;
  const [k1, k2, w] = list.slice(-3);
  const part = (s, [from, to]) => near(s.args[1], from) && near(s.args[2], to - from);
  return part(k1, CLIPS.keywords[0]) && part(k2, CLIPS.keywords[1]) && part(w, CLIPS.word) &&
    near(k1.args[0] - w.args[0], SOUNDTRACK.keywords_at[0] - SOUNDTRACK.word_at) &&
    near(k2.args[0] - w.args[0], SOUNDTRACK.keywords_at[1] - SOUNDTRACK.word_at) &&
    k1.lead > SOUNDTRACK.keywords_at[0] && k1.lead < SOUNDTRACK.keywords_at[0] + 0.2;
}

await openWords({ card: cartoonCard({ voice_url: "/media/voice/word-7-clips.wav", voice_clips: CLIPS }), audio: () => RECORDING });
{
  await page.waitForSelector("#cards .card .replay img");
  await sleep(300);
  await tapCartoon();
  const list = await startsAtLeast(3);
  check("cartoon with clips: each keyword and the word scheduled at its beat, with its offset and duration", list.length === 3 && scheduled(list), JSON.stringify(list));
  await sleep(3200);
  const s = await state();
  check("cartoon with clips: the device voice says nothing, nothing asked", s.spoken.length === 0 && voiceCalls.length === 0, JSON.stringify({ spoken: s.spoken, calls: voiceCalls.length }));

  await reset();
  await tapCartoon();
  await startsAtLeast(3);
  const stopped = await page.evaluate(() => { window.__stopped = 0; window.SlowkaSound.stop(); return window.__stopped; });
  check("stop() silences every scheduled clip", stopped === 3, `${stopped} stopped`);

  await reset();
  await page.tap("#cards .card .speak");
  const word = await startsAtLeast(1, 3000);
  await sleep(300);
  const w = await state();
  check("the word's button plays the Polish clip, not the device voice", word.length === 1 && near(word[0].args[1], CLIPS.word[0]) &&
    near(word[0].args[2], CLIPS.word[1] - CLIPS.word[0]) && !w.spoken.includes("pies"), JSON.stringify({ word, spoken: w.spoken }));
  await sleep(900); // the word's clip has ended
  const held = await page.evaluate(() => { window.__stopped = 0; window.SlowkaSound.stop(); return window.__stopped; });
  check("a finished word clip is let go (stop() finds nothing left to stop)", held === 0, `${held} stopped`);

  await reset();
  await toggle();
  const story = await startsAtLeast(1, 3000);
  check("the story starts at story_at", story.length === 1 && near(story[0].args[1], CLIPS.story_at), JSON.stringify(story));
  check("one download for the cartoon, the word and the story", mediaCalls.length === 1, JSON.stringify(mediaCalls));
  await toggle();
}

await openWords({ card: cartoonCard({ voice_url: "/media/voice/word-7-noclips.wav", voice_clips: null }), audio: () => RECORDING });
{
  await page.waitForSelector("#cards .card .replay img");
  await tapCartoon();
  await sleep(3300);
  const s = await state();
  const list = await starts();
  check("voice_clips null: the cartoon uses the device voice, nothing fetched", saidByDevice(s) && list.length === 0 && mediaCalls.length === 0 && voiceCalls.length === 0,
    JSON.stringify({ spoken: s.spoken, list, mediaCalls }));
  await reset();
  await toggle();
  const story = await startsAtLeast(1, 3000);
  check("voice_clips null: the story starts at 0", story.length === 1 && story[0].args[1] === 0, JSON.stringify(story));
  await toggle();
}

await openWords({ card: cartoonCard({ voice_url: "/media/voice/word-7-slow.wav", voice_clips: CLIPS }), audio: () => RECORDING, audioDelay: 2500 });
{
  await page.waitForSelector("#cards .card .replay img");
  await page.evaluate(() => {
    window.__cartoons = 0;
    const sound = window.SlowkaSound;
    const play = sound.play;
    sound.play = (...args) => { window.__cartoons += 1; return play(...args); };
  });
  const tapped = Date.now();
  await tapCartoon();
  await sleep(150);
  await tapCartoon(); // during the wait
  await until(() => page.evaluate(() => window.__cartoons >= 1), 4000);
  const waited = Date.now() - tapped;
  check("slow recording: the cartoon starts after the 1.5 s wait", waited >= 1300 && waited < 2600, `${waited} ms`);
  await sleep(3300);
  const s = await state();
  const cartoons = await page.evaluate(() => window.__cartoons);
  check("slow recording: the device voice, and one cartoon for two taps", cartoons === 1 && saidByDevice(s) && (await starts()).length === 0,
    JSON.stringify({ cartoons, spoken: s.spoken }));
  await reset();
  await tapCartoon(); // the recording arrived meanwhile and was kept
  const list = await startsAtLeast(3);
  await sleep(3200);
  const t = await state();
  check("slow recording: the next tap plays the clips", scheduled(list) && t.spoken.length === 0 && mediaCalls.length === 1, JSON.stringify({ list, spoken: t.spoken, mediaCalls }));
}

{
  const recording = { state: "recording", url: null, message: "" };
  await openWords({
    card: cartoonCard(),
    audio: () => RECORDING,
    voice: (method) => (method === "POST" ? recording : { state: "ready", url: "/media/voice/word-7-made.wav", message: "", clips: CLIPS }),
  });
  await page.waitForSelector("#cards .card .replay img");
  await tapCartoon();
  await sleep(3300);
  const s = await state();
  check("no recording yet: the device voice now and one quiet POST", voiceCalls.length === 1 && voiceCalls[0].method === "POST" && voiceCalls[0].input.kind === "word" &&
    voiceCalls[0].input.id === 7 && saidByDevice(s) && (await starts()).length === 0, JSON.stringify({ calls: voiceCalls, spoken: s.spoken }));
  check("no recording yet: no status line, no notice", s.notice === "" && (await statusOf("#cards .card")).text === "", s.notice);
  await reset();
  await tapCartoon();
  const list = await startsAtLeast(3);
  check("the next tap looks once with GET, then plays the clips", voiceCalls.length === 2 && voiceCalls[1].method === "GET" && scheduled(list),
    JSON.stringify({ calls: voiceCalls.map((c) => c.method), list }));
  await sleep(3200);
  await tapCartoon();
  await startsAtLeast(6);
  check("then nothing more is asked", voiceCalls.length === 2, JSON.stringify(voiceCalls.map((c) => c.method)));
}

await openWords({ card: cartoonCard(), voice: () => ({ state: "off", url: null, message: "" }) });
{
  await page.waitForSelector("#cards .card .replay img");
  await tapCartoon();
  await sleep(3300);
  await tapCartoon();
  await sleep(3300);
  const s = await state();
  check("off: one quiet POST in all, the device voice each time", voiceCalls.length === 1 && s.spoken.filter((w) => w === "Pesce").length === 2 &&
    (await starts()).length === 0, JSON.stringify({ calls: voiceCalls.length, spoken: s.spoken }));
}

{
  const recording = { state: "recording", url: null, message: "" };
  await openWords({ card: cartoonCard(), audio: () => RECORDING, voice: () => recording });
  await page.waitForSelector("#cards .card .replay img");
  for (let i = 0; i < 3; i++) {
    await tapCartoon();
    await sleep(3300);
  }
  check("still recording: one quiet POST, then a single GET on the next tap, then nothing", voiceCalls.map((c) => c.method).join(",") === "POST,GET",
    JSON.stringify(voiceCalls.map((c) => c.method)));
  // More than 5 s after that look, a tap looks again: the card is not stuck on the device
  // voice until the page is reloaded.
  await sleep(2000);
  await tapCartoon();
  await sleep(3300);
  check("still recording, later: a tap more than 5 s after the last look asks once more", voiceCalls.map((c) => c.method).join(",") === "POST,GET,GET",
    JSON.stringify(voiceCalls.map((c) => c.method)));
}

await openWords({
  card: cartoonCard({ sound_parts: [{ part: "p", keyword: "PESCE" }, { part: "i", keyword: "ESSE" }, { part: "es", keyword: "ISOLA" }],
    voice_url: "/media/voice/word-7-other.wav", voice_clips: CLIPS }),
  audio: () => RECORDING, audioDelay: 2500,
});
{
  await page.waitForSelector("#cards .card .replay img");
  await page.evaluate(() => {
    window.__cartoonAt = 0;
    const sound = window.SlowkaSound;
    const play = sound.play;
    sound.play = (...args) => { window.__cartoonAt = Date.now(); return play(...args); };
  });
  const tapped = await page.evaluate(() => Date.now());
  await tapCartoon();
  const at = await until(() => page.evaluate(() => window.__cartoonAt), 4000);
  check("clips for another number of keywords: no wait, nothing downloaded", at && at - tapped < 700 && mediaCalls.length === 0,
    JSON.stringify({ waited: at - tapped, mediaCalls }));
  await sleep(3000);
}

await openWords({
  card: cartoonCard({ voice_url: "/media/voice/word-7-a.wav", voice_clips: CLIPS }),
  more: [cartoonCard({ id: 8, polish: "kot", voice_url: "/media/voice/word-8-b.wav", voice_clips: CLIPS })],
  audio: () => RECORDING, audioDelay: 2500,
});
{
  await until(async () => (await page.$$("#cards .card .replay img")).length === 2);
  await page.evaluate(() => {
    window.__cartoonIds = [];
    const sound = window.SlowkaSound;
    const play = sound.play;
    sound.play = (track, c) => { window.__cartoonIds.push(c && c.id); return play(track, c); };
  });
  const [a, b] = await page.$$("#cards .card .replay");
  await a.tap();
  await sleep(150);
  await b.tap();
  await sleep(150);
  await a.tap(); // back to the first, still waiting: it is the latest tap
  await sleep(2500);
  const ids = await page.evaluate(() => window.__cartoonIds);
  check("A, then B, then A again during the wait: A plays, once", JSON.stringify(ids) === "[7]", JSON.stringify(ids));
  await sleep(2500);
}

check("no page errors and no policy violations", errors.length === 0, errors.join(" | "));
await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`${results.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
