// Ink: drawing on a studied page with a pen, a mouse or a finger, kept with the study
// session like the text marks. Top frame only. marks.js loads the session's marks and
// hands this script the strokes (and the text marks that have a note, shown as small
// "note" tags at the end of their passage).
//
// Strokes are drawn in an SVG inside a closed shadow root, in a zero-size box at the
// document's top left corner, so they scroll with the page by themselves and never take
// a click: the box and the SVG ignore the pointer. Only while draw mode is on does a
// transparent layer cover the window and take the pointer.
//
// Each stroke's points are kept relative to an origin, and the origin is tied to what
// it was drawn on, so the stroke follows the page when it reflows:
//   - next to text: the character nearest to the middle of the stroke (found again like
//     a text mark), and the stroke scales with that character's height;
//   - on a picture, video, canvas or drawing: that element, scaling with its width;
//   - else, or when neither is found any more: the same place in the document.
//
// A stroke belongs to the surface it was drawn on: the live page, or the session's saved
// copy (a PDF, see copy.js). It is also shown on the other one when it can be tied to text
// there: drawn at the character it was drawn next to, scaled with that character's height.
// The two lay their text out differently (font size, line breaks), so a circle round a word
// or a note beside a line lands on the same words, a long underline may not. A stroke of
// the other surface that has no text, or whose text is not there, is not drawn; it is only
// ever saved as it was, on its own surface.

(() => {
  if (window.top !== window) return;
  const KEY = "__studyCompanionInk";
  const previous = globalThis[KEY];
  if (previous && previous.alive()) return; // already running
  if (previous) previous.teardown(); // left from before the extension was reloaded

  const COLORS = ["red", "blue", "green", "black"];
  const HEX = { red: "#e03131", blue: "#1c6fd6", green: "#2b9348", black: "#212529" };
  const WIDTHS = { fine: 2.5, bold: 6 };
  const NOTE_HEX = { yellow: "#ffd400", green: "#3cc86e", blue: "#4696ff", pink: "#ff5aaa" };
  const MAX_POINTS = 2000;
  const ERASER = 9; // radius in CSS pixels
  const SVG = "http://www.w3.org/2000/svg";
  const MEDIA = "img, video, canvas, svg, picture, iframe, embed, object";
  // The live page, or the session's saved copy (copy.html sets this before loading us).
  const SURFACE = globalThis.__studyCompanionSurface === "copy" ? "copy" : "page";

  let session = null; // { id } when the page has a study session
  const strokes = new Map(); // key -> stroke (see makeStroke)
  let nextKey = 1;
  let on = false; // draw mode
  let tool = "pen";
  let color = "red";
  let widthName = "fine";
  let drawing = null; // { pointerId, pen, points: [[x, y, pressure]] in document coordinates }
  let erasing = null; // { pointerId, removed: [] }
  const undo = []; // { type: "add", key } | { type: "erase", strokes: [...] }
  let ui = null;
  let noted = []; // [{ id, note, color, range }] from marks.js
  let index = null; // the page text, from marks.js; rebuilt when the page changes
  let indexDirty = true;
  let textVersion = 0; // goes up when the page text itself changes, not only its nodes
  let meta = new WeakMap(); // element -> { scroller, fixed }
  let followScroll = false; // some ink sits in a fixed or sticky box
  let layoutQueued = false;
  let layoutTimer = null;
  let observer = null;
  let resizer = null;
  let reported = "";
  let openNote = null; // the note tag whose bubble is open

  const alive = () => {
    try {
      return Boolean(chrome.runtime && chrome.runtime.id);
    } catch {
      return false;
    }
  };
  const marksApi = () => {
    const api = globalThis.__studyCompanionMarks;
    return api && api.alive() ? api : null;
  };

  async function send(message) {
    if (!alive()) {
      teardown();
      throw new Error("The extension was reloaded. Reload this page.");
    }
    const reply = await chrome.runtime.sendMessage(message);
    if (!reply || !reply.ok) throw new Error((reply && reply.error) || "No answer from the extension.");
    return reply;
  }

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
  const round1 = (value) => Math.round(value * 10) / 10;

  // What the server takes (web.py InkTextRef, InkElementRef, InkDocRef). The text and
  // element parts of an anchor only help to find the place again: one that would break a
  // bound is left out, and the document position alone puts the stroke back.
  const LIMIT = 1_000_000;
  const coord = (value) => Number.isFinite(value) && Math.abs(value) <= LIMIT;
  // The document position may go further: a stroke far down a very long page keeps its place.
  const DOC_LIMIT = 1_000_000_000;
  const docCoord = (value) => (Number.isFinite(value) ? clamp(value, -DOC_LIMIT, DOC_LIMIT) : 0);
  const LONE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g;
  const wellFormed = (value) => String(value).replace(LONE, "\ufffd");
  // True when `at` falls between the two halves of a surrogate pair (an emoji, say): the
  // server stores UTF-8, which has no room for half a character.
  const splits = (text, at) => at > 0 && at < text.length &&
    /[\udc00-\udfff]/.test(text[at]) && /[\ud800-\udbff]/.test(text[at - 1]);
  // text.slice(from, to), shrunk so it never cuts a character in two.
  function cut(text, from, to = text.length) {
    let a = clamp(from, 0, text.length);
    let b = clamp(to, 0, text.length);
    if (splits(text, a)) a += 1;
    if (splits(text, b)) b -= 1;
    return a < b ? wellFormed(text.slice(a, b)) : "";
  }
  const validText = (ref) => ref.exact.length >= 1 && [...ref.exact].length <= 80 &&
    ref.prefix.length <= 200 && ref.suffix.length <= 200 && Number.isInteger(ref.at) && ref.at >= 0 && ref.at <= 80 &&
    coord(ref.dx) && coord(ref.dy) && Number.isFinite(ref.h) && ref.h > 0 && ref.h <= 2000;
  const validElement = (ref) => ref.tag.length >= 1 && ref.tag.length <= 40 && ref.path.length <= 1000 &&
    ref.src.length <= 2000 && Boolean(ref.path || ref.src) && Number.isInteger(ref.index) && ref.index >= 0 &&
    ref.index <= 100_000 && coord(ref.dx) && coord(ref.dy) && Number.isFinite(ref.w) && ref.w > 0 && ref.w <= 100_000;

  // ---------- shapes ----------

  function bounds(points) {
    let x0 = Infinity;
    let y0 = Infinity;
    let x1 = -Infinity;
    let y1 = -Infinity;
    for (const [x, y] of points) {
      if (x < x0) x0 = x;
      if (y < y0) y0 = y;
      if (x > x1) x1 = x;
      if (y > y1) y1 = y;
    }
    return { x0, y0, x1, y1 };
  }

  const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  const xy = (p) => `${round1(p[0])} ${round1(p[1])}`;

  // A smooth line through the points (for strokes of even width).
  function linePath(points) {
    if (points.length === 1) return `M${xy(points[0])} l0.01 0`;
    let d = `M${xy(points[0])}`;
    for (let i = 1; i < points.length - 1; i += 1) d += ` Q${xy(points[i])} ${xy(mid(points[i], points[i + 1]))}`;
    return `${d} L${xy(points[points.length - 1])}`;
  }

  const halfWidth = (width, pressure) => (width * (0.35 + 1.3 * pressure)) / 2;

  // The outline of a stroke whose width follows the pen's pressure, filled.
  function outlinePath(points, width) {
    const n = points.length;
    const w = points.map((p) => halfWidth(width, p[2]));
    if (n === 1) {
      const [x, y] = points[0];
      const r = round1(w[0]);
      return `M${round1(x - r)} ${round1(y)} a${r} ${r} 0 1 0 ${2 * r} 0 a${r} ${r} 0 1 0 ${-2 * r} 0`;
    }
    const left = [];
    const right = [];
    for (let i = 0; i < n; i += 1) {
      const a = points[Math.max(0, i - 1)];
      const b = points[Math.min(n - 1, i + 1)];
      const tx = b[0] - a[0];
      const ty = b[1] - a[1];
      const length = Math.hypot(tx, ty) || 1;
      const nx = -ty / length;
      const ny = tx / length;
      const [x, y] = points[i];
      left.push([x + nx * w[i], y + ny * w[i]]);
      right.push([x - nx * w[i], y - ny * w[i]]);
    }
    const side = (list) => {
      let d = "";
      for (let i = 1; i < list.length - 1; i += 1) d += ` Q${xy(list[i])} ${xy(mid(list[i], list[i + 1]))}`;
      return `${d} L${xy(list[list.length - 1])}`;
    };
    right.reverse();
    const endCap = round1(w[n - 1]);
    const startCap = round1(w[0]);
    return `M${xy(left[0])}${side(left)} A${endCap} ${endCap} 0 0 0 ${xy(right[0])}${side(right)} A${startCap} ${startCap} 0 0 0 ${xy(left[0])} Z`;
  }

  function segmentDistance(px, py, a, b) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const length = dx * dx + dy * dy;
    const t = length ? clamp(((px - a[0]) * dx + (py - a[1]) * dy) / length, 0, 1) : 0;
    return Math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy));
  }

  // ---------- strokes ----------

  // A stroke: its points relative to its origin, how to find the origin again, and its
  // place on the page now ({ x, y, s } in document coordinates, s the scale).
  function makeStroke({ id = null, color: strokeColor, width, points, anchor, quote = "", key, surface = SURFACE }) {
    const pressures = points.map((p) => p[2]);
    const pressure = Math.max(...pressures) - Math.min(...pressures) > 0.05;
    const reach = halfWidth(width, pressure ? Math.max(...pressures) : 0.5);
    const box = bounds(points);
    return {
      key: key || nextKey++,
      id,
      color: strokeColor,
      width,
      points,
      pressure,
      anchor,
      quote,
      surface, // where it was drawn: SURFACE, or the other one (a visiting stroke)
      box: { x0: box.x0 - reach, y0: box.y0 - reach, x1: box.x1 + reach, y1: box.y1 + reach },
      place: null,
      range: null, // the character it is tied to
      element: null, // or the element
      outer: null, // <g> (clip) > <g> (place) > <path>
      inner: null,
      path: null,
      state: id ? "saved" : "new",
      savedAt: 0,
      erased: false,
    };
  }

  function fromMark(mark) {
    const anchor = mark.anchor || {};
    const flat = Array.isArray(anchor.points) ? anchor.points : [];
    const points = [];
    for (let i = 0; i + 2 < flat.length; i += 3) points.push([flat[i], flat[i + 1], flat[i + 2]]);
    if (!points.length || !anchor.doc) return null;
    // Only the hints and the document position stay in the anchor: the points, the width
    // and the surface are the stroke's own.
    const { surface, width, points: _flat, ...hints } = anchor;
    return makeStroke({
      id: mark.id, color: mark.color, width: width || WIDTHS.fine, points, anchor: hints, quote: mark.quote,
      surface: surface === "copy" ? "copy" : "page",
    });
  }

  const visiting = (stroke) => stroke.surface !== SURFACE;

  function toMark(stroke) {
    const flat = [];
    for (const [x, y, p] of stroke.points) flat.push(round1(x), round1(y), Math.round(p * 100) / 100);
    return {
      kind: "ink",
      quote: stroke.quote,
      color: stroke.color,
      anchor: { ...stroke.anchor, surface: stroke.surface, width: stroke.width, points: flat },
    };
  }

  function render(stroke) {
    if (!stroke.outer) {
      stroke.outer = document.createElementNS(SVG, "g");
      stroke.inner = document.createElementNS(SVG, "g");
      stroke.path = document.createElementNS(SVG, "path");
      stroke.inner.append(stroke.path);
      stroke.outer.append(stroke.inner);
    }
    if (!stroke.outer.isConnected) ui.strokes.append(stroke.outer);
    const { path } = stroke;
    const hex = HEX[stroke.color] || HEX.red;
    if (stroke.pressure) {
      path.setAttribute("d", outlinePath(stroke.points, stroke.width));
      path.setAttribute("fill", hex);
      path.removeAttribute("stroke");
    } else {
      path.setAttribute("d", linePath(stroke.points));
      path.setAttribute("fill", "none");
      path.setAttribute("stroke", hex);
      path.setAttribute("stroke-width", String(stroke.width));
    }
    // Not saved: faded and dashed, with an outline round a pressure stroke's fill.
    const failed = stroke.state === "failed";
    stroke.outer.classList.toggle("failed", failed);
    if (failed && stroke.pressure) {
      path.setAttribute("stroke", hex);
      path.setAttribute("stroke-width", "1.5");
    }
  }

  function addStroke(stroke) {
    strokes.set(stroke.key, stroke);
    if (ui) render(stroke);
    return stroke;
  }

  function dropStroke(stroke) {
    strokes.delete(stroke.key);
    if (stroke.outer) stroke.outer.remove();
  }

  // The background worker has to be this version's. Chrome can keep an older one after an
  // update: a 0.4.0 worker sent strokes as text marks, which were refused, or, in blue or
  // green, kept as highlights. So ask before saving, and check what comes back.
  const NOT_UPDATED = "Study Companion is updated, but Chrome is not running all of it yet. Open its side panel: it says what to do.";
  let workerAsked = null;
  function workerCurrent() {
    if (!workerAsked) {
      const asked = chrome.runtime.sendMessage({ type: "worker:hello" }).then(
        (reply) => Boolean(reply && reply.version === chrome.runtime.getManifest().version),
        () => false,
      );
      workerAsked = asked;
      asked.then((ok) => {
        if (!ok && workerAsked === asked) workerAsked = null; // ask again: the panel may repair it
      });
    }
    return workerAsked;
  }

  async function save(stroke) {
    stroke.state = "saving";
    stroke.error = "";
    render(stroke);
    report();
    try {
      if (!alive()) await send({}); // throws: the extension was reloaded
      if (!(await workerCurrent())) throw new Error(NOT_UPDATED);
      const { mark } = await send({ type: "marks:add", mark: toMark(stroke) });
      if (!mark || mark.kind !== "ink") throw new Error(NOT_UPDATED);
      stroke.id = mark.id;
      stroke.state = "saved";
      stroke.savedAt = Date.now();
      adoptAnchor(stroke, mark.anchor);
      const api = marksApi();
      if (api) api.adopt(mark);
      if (stroke.erased) await forget(stroke); // rubbed out while it was being saved
      else if (!unsavedCount()) showMessage("");
    } catch (error) {
      stroke.state = "failed";
      stroke.error = error.message;
      showMessage(`Not saved: ${error.message}`, true);
    }
    if (stroke.outer && strokes.get(stroke.key) === stroke) render(stroke); // not if rubbed out meanwhile
    report();
  }

  // The server keeps a stroke without a text or element part it could not take (or the
  // worker sent it again without them): show the stroke as the next visit will.
  function adoptAnchor(stroke, saved) {
    if (!saved || !saved.doc) return;
    const had = stroke.anchor;
    if (Boolean(saved.text) === Boolean(had.text) && Boolean(saved.element) === Boolean(had.element)) return;
    stroke.anchor = { doc: saved.doc };
    if (saved.text) stroke.anchor.text = saved.text;
    if (saved.element) stroke.anchor.element = saved.element;
    stroke.range = null;
    stroke.element = null;
    queueLayout();
  }

  const unsavedCount = () => [...strokes.values()].filter((stroke) => stroke.state === "failed").length;
  const savingCount = () => [...strokes.values()].filter((stroke) => stroke.state === "saving").length;

  async function forget(stroke) {
    stroke.erased = true;
    if (stroke.id == null) return; // deleted once it is saved; a failed one never was
    try {
      await send({ type: "marks:delete", id: stroke.id });
      const api = marksApi();
      if (api) api.forget(stroke.id);
    } catch (error) {
      showMessage(`Not deleted: ${error.message}`);
    }
    report();
  }

  function retry() {
    const failed = [...strokes.values()].filter((stroke) => stroke.state === "failed");
    for (const stroke of failed) save(stroke);
    return failed.length;
  }

  // ---------- where a stroke goes ----------

  function textIndex() {
    const api = marksApi();
    if (!api) return null;
    if (!index || indexDirty) {
      const before = index;
      index = api.text.buildIndex();
      indexDirty = false;
      if (!before || before.text !== index.text) textVersion += 1;
    }
    return index;
  }

  // The character the stroke is tied to, found again in the page text if the page changed.
  function textRange(stroke) {
    const ref = stroke.anchor.text;
    const cached = stroke.range;
    if (cached && cached.startContainer.isConnected && cached.toString() === ref.exact[ref.at]) return cached;
    stroke.range = null;
    const api = marksApi();
    const idx = textIndex();
    if (!api || !idx) return null;
    // Not in this text when last looked for: not searched again until the text changes.
    // Strokes of the other surface whose text is not here would otherwise search the
    // whole of a long copy at every scroll and zoom step.
    if (stroke.missedIn === textVersion) return null;
    const at = api.text.locate(idx, { quote: ref.exact, anchor: { prefix: ref.prefix, suffix: ref.suffix } });
    if (at < 0 || (visiting(stroke) && !sameContext(api, idx.text, at, ref))) {
      stroke.missedIn = textVersion;
      return null;
    }
    stroke.range = api.text.rangeFor(idx, at + ref.at, at + ref.at + 1);
    return stroke.range;
  }

  // The best place for a word is found even where none of the text round it agrees: a
  // short word of the other surface ("the", "cell") would then be drawn at any one of its
  // places here. A stroke of the other surface needs some of its text round it too.
  function sameContext(api, text, at, ref) {
    const prefix = api.text.normalize(ref.prefix);
    const suffix = api.text.normalize(ref.suffix);
    const need = Math.min(16, prefix.length + suffix.length);
    const before = text.slice(Math.max(0, at - prefix.length), at);
    const after = text.slice(at + ref.exact.length, at + ref.exact.length + suffix.length);
    let shared = 0;
    while (shared < before.length && shared < prefix.length && before[before.length - 1 - shared] === prefix[prefix.length - 1 - shared]) shared += 1;
    let ahead = 0;
    while (ahead < after.length && ahead < suffix.length && after[ahead] === suffix[ahead]) ahead += 1;
    return shared + ahead >= need;
  }

  const srcOf = (element) => element.currentSrc || element.getAttribute("src") || element.getAttribute("data") || "";

  function findElement(stroke) {
    const ref = stroke.anchor.element;
    if (stroke.element && stroke.element.isConnected) return stroke.element;
    let element = null;
    try {
      element = ref.path ? document.querySelector(ref.path) : null;
    } catch {
      element = null;
    }
    if (element && element.localName !== ref.tag) element = null;
    if (ref.src && (!element || srcOf(element) !== ref.src)) {
      const all = [...document.getElementsByTagName(ref.tag)];
      let best = null;
      all.forEach((candidate, i) => {
        if (srcOf(candidate) === ref.src && (!best || Math.abs(i - ref.index) < Math.abs(best.i - ref.index))) best = { candidate, i };
      });
      element = best ? best.candidate : null;
    }
    stroke.element = element;
    return element;
  }

  // The scrolling box (one that fills a good part of the window: app layouts) ink inside
  // it is clipped to, and whether it sits in a fixed or sticky box.
  function metaOf(element) {
    let found = meta.get(element);
    if (found) return found;
    found = { scroller: null, fixed: false };
    const root = document.scrollingElement || document.documentElement;
    for (let node = element; node && node !== document.documentElement; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.position === "fixed" || style.position === "sticky") found.fixed = true;
      if (!found.scroller && node !== document.body && node !== root &&
          /(auto|scroll|overlay)/.test(style.overflowY + style.overflowX) &&
          (node.scrollHeight > node.clientHeight + 1 || node.scrollWidth > node.clientWidth + 1) &&
          node.clientHeight >= innerHeight * 0.4) found.scroller = node;
    }
    meta.set(element, found);
    return found;
  }

  function place(stroke, origin, clips) {
    const { anchor } = stroke;
    const away = visiting(stroke);
    let x;
    let y;
    let s = 1;
    let hidden = false;
    let tiedTo = null;
    // On the copy a stroke drawn there is tied to its PDF page first: exact at any zoom. A
    // stroke from the other surface only goes by its text: its element and document
    // position are of the other surface.
    if (anchor.element && !away) {
      const element = findElement(stroke);
      if (element) {
        const box = element.getBoundingClientRect();
        if (box.width > 0) {
          s = clamp(box.width / anchor.element.w, 0.1, 10);
          x = box.left - origin.left + anchor.element.dx * s;
          y = box.top - origin.top + anchor.element.dy * s;
          tiedTo = element;
        } else {
          hidden = true;
        }
      }
    }
    if (x === undefined && !hidden && anchor.text) {
      const range = textRange(stroke);
      if (range) {
        const box = range.getClientRects()[0];
        if (box && (box.width || box.height)) {
          // A stroke of the other surface: its text there has another size (the print's, at
          // the copy's zoom then and now), so let it scale as far as a sheet does.
          s = away ? clamp(box.height / anchor.text.h, 0.1, 10) : clamp(box.height / anchor.text.h, 0.5, 2);
          x = box.left - origin.left + anchor.text.dx * s;
          y = box.top - origin.top + anchor.text.dy * s;
          tiedTo = range.startContainer.parentElement;
        } else {
          hidden = true; // its text is hidden now (a closed section, a collapsed menu)
        }
      }
    }
    // Not drawn here: its text is not on this surface.
    if (away && x === undefined) hidden = true;
    const approx = !hidden && x === undefined && Boolean(anchor.text || anchor.element);
    if (x === undefined) {
      x = anchor.doc.x;
      y = anchor.doc.y;
      s = 1;
    }
    stroke.place = { x, y, s, hidden, approx };
    if (!stroke.outer) return;
    stroke.outer.style.display = hidden ? "none" : "";
    stroke.outer.classList.toggle("approx", approx);
    const transform = `translate(${round1(x)} ${round1(y)}) scale(${Math.round(s * 1000) / 1000})`;
    if (stroke.inner.getAttribute("transform") !== transform) stroke.inner.setAttribute("transform", transform);
    const found = tiedTo ? metaOf(tiedTo) : null;
    if (found && found.fixed) followScroll = true;
    if (found && found.scroller) {
      if (!clips.has(found.scroller)) clips.set(found.scroller, `clip${clips.size}`);
      stroke.outer.setAttribute("clip-path", `url(#${clips.get(found.scroller)})`);
    } else {
      stroke.outer.removeAttribute("clip-path");
    }
  }

  function layout() {
    layoutQueued = false;
    if (!ui) return;
    if (!alive()) return teardown();
    if (!ui.host.isConnected) document.documentElement.append(ui.host);
    const origin = ui.host.getBoundingClientRect();
    const clips = new Map();
    followScroll = false;
    for (const stroke of strokes.values()) place(stroke, origin, clips);
    const rects = [];
    for (const [scroller, id] of clips) {
      const box = scroller.getBoundingClientRect();
      const rect = document.createElementNS(SVG, "rect");
      rect.setAttribute("x", String(box.left + scroller.clientLeft - origin.left));
      rect.setAttribute("y", String(box.top + scroller.clientTop - origin.top));
      rect.setAttribute("width", String(scroller.clientWidth));
      rect.setAttribute("height", String(scroller.clientHeight));
      const clip = document.createElementNS(SVG, "clipPath");
      clip.id = id;
      clip.setAttribute("clipPathUnits", "userSpaceOnUse");
      clip.append(rect);
      rects.push(clip);
    }
    ui.defs.replaceChildren(...rects);
    placeNotes(origin);
    report();
  }

  function queueLayout() {
    if (layoutQueued || !ui) return;
    layoutQueued = true;
    requestAnimationFrame(layout);
  }

  // Page changes come in bursts: lay out at most four times a second for them.
  function pageChanged() {
    indexDirty = true;
    meta = new WeakMap();
    if (!layoutTimer) {
      layoutTimer = setTimeout(() => {
        layoutTimer = null;
        queueLayout();
      }, 250);
    }
  }

  // ---------- tying a new stroke to the page ----------

  function solidChar(node, offset) {
    const api = marksApi();
    const data = node.data;
    for (let k = 0; k < 8; k += 1) {
      for (const at of [offset + k, offset - 1 - k]) {
        if (at >= 0 && at < data.length && !api.text.isSpace(data.charCodeAt(at))) return at;
      }
    }
    return -1;
  }

  // The visible character nearest to a point of the window, looking further out in
  // rings until one is close enough. Height counts four times as much as width, so a note
  // in the margin goes with the line beside it rather than a nearer word a line below.
  function nearestChar(idx, x, y) {
    let best = null;
    const probe = (px, py) => {
      if (px < 0 || py < 0 || px >= innerWidth || py >= innerHeight) return;
      const caret = document.caretRangeFromPoint(px, py);
      if (!caret) return;
      const node = caret.startContainer;
      if (node.nodeType !== Node.TEXT_NODE || !idx.byNode.has(node)) return;
      const at = solidChar(node, caret.startOffset);
      if (at < 0) return;
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + 1);
      const box = range.getBoundingClientRect();
      if (!box.width && !box.height) return;
      const d = Math.max(box.left - x, 0, x - box.right) + 4 * Math.max(box.top - y, 0, y - box.bottom);
      if (!best || d < best.d) best = { d, node, at, box };
    };
    probe(x, y);
    for (const radius of [16, 40, 80, 140, 220, 320, 450]) {
      if (best && best.d <= radius * 0.6) break;
      const steps = radius < 60 ? 8 : 16;
      for (let i = 0; i < steps; i += 1) {
        const angle = (i / steps) * 2 * Math.PI;
        probe(x + radius * Math.cos(angle), y + radius * Math.sin(angle));
      }
    }
    return best;
  }

  function cssPath(element) {
    const parts = [];
    for (let node = element; node && node !== document.documentElement; node = node.parentElement) {
      if (node.id) {
        const selector = `#${CSS.escape(node.id)}`;
        if (document.querySelectorAll(selector).length === 1) {
          parts.unshift(selector);
          break;
        }
      }
      let k = 1;
      for (let sibling = node.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (sibling.localName === node.localName) k += 1;
      }
      parts.unshift(`${CSS.escape(node.localName)}:nth-of-type(${k})`);
    }
    const path = wellFormed(parts.join(" > "));
    return path.length <= 1000 ? path : ""; // a cut path would find nothing
  }

  // The page text under a stroke, or near it: sent to the AI with the session's marks,
  // and shown in the panel's list.
  function nearText(idx, charAt, box) {
    const api = marksApi();
    const caretAt = (px, py) => {
      const caret = document.caretRangeFromPoint(clamp(px, 0, innerWidth - 1), clamp(py, 0, innerHeight - 1));
      if (!caret || caret.startContainer.nodeType !== Node.TEXT_NODE || !idx.byNode.has(caret.startContainer)) return -1;
      return api.text.offsetOf(idx, caret.startContainer, caret.startOffset);
    };
    const middle = (box.top + box.bottom) / 2;
    let a = caretAt(box.left + 2, middle);
    let b = caretAt(box.right - 2, middle);
    if (a > b) [a, b] = [b, a];
    let quote = a >= 0 && b - a <= 300 ? cut(idx.text, a, b) : "";
    if (quote.trim().length < 3) {
      const from = Math.max(0, charAt - 40);
      const to = Math.min(idx.text.length, charAt + 40);
      quote = cut(idx.text, from, to);
      if (from > 0) quote = quote.replace(/^\S*\s/, "");
      if (to < idx.text.length) quote = quote.replace(/\s\S*$/, "");
    }
    quote = quote.trim();
    return cut(quote, 0, 300);
  }

  // Ties a new stroke to the character nearest to (cx, cy), the middle of its box in the
  // window: sets anchor.text, and returns the text by it ("" when there is none).
  function tieToText(anchor, cx, cy, box) {
    const api = marksApi();
    const idx = textIndex();
    if (!api || !idx) return "";
    const near = nearestChar(idx, cx, cy);
    if (!near) return "";
    const p = api.text.offsetOf(idx, near.node, near.at);
    const quote = nearText(idx, p, box);
    if (idx.text[p] !== near.node.data[near.at]) return quote;
    let start = p;
    let end = p + 1;
    while (start > 0 && idx.text[start - 1] !== " " && p - start < 39) start -= 1;
    while (end < idx.text.length && idx.text[end] !== " " && end - p < 40) end += 1;
    // Never between the halves of an emoji: the word keeps the character at p.
    if (splits(idx.text, start)) start += start < p ? 1 : -1;
    if (splits(idx.text, end)) end += end - 1 === p ? 1 : -1;
    const word = {
      exact: wellFormed(idx.text.slice(start, end)),
      at: p - start,
      prefix: cut(idx.text, start - 64, start),
      suffix: cut(idx.text, end, end + 64),
      dx: round1(box.left - near.box.left),
      dy: round1(box.top - near.box.top),
      h: Math.max(1, round1(near.box.height)),
    };
    if (validText(word)) anchor.text = word;
    return quote;
  }

  // How to find a new stroke's origin again; `box` is its bounding box in the window.
  function anchorFor(box, origin) {
    const anchor = {
      doc: {
        x: docCoord(round1(box.left - origin.left)),
        y: docCoord(round1(box.top - origin.top)),
        vw: clamp(document.documentElement.clientWidth || 0, 0, 100_000),
      },
    };
    let quote = "";
    const cx = clamp((box.left + box.right) / 2, 0, innerWidth - 1);
    const cy = clamp((box.top + box.bottom) / 2, 0, innerHeight - 1);
    ui.root.classList.add("probing"); // let hit tests through the layer
    try {
      const hit = document.elementFromPoint(cx, cy);
      // A page of the saved copy: it has a fixed layout and only changes size with the
      // zoom, so the stroke is tied to the page and scales with it, exactly.
      const sheet = hit && hit.closest ? hit.closest("[data-ink-surface]") : null;
      if (sheet && sheet.id) {
        const rect = sheet.getBoundingClientRect();
        const ref = {
          tag: sheet.localName,
          path: wellFormed(`#${CSS.escape(sheet.id)}`),
          src: "",
          index: 0,
          dx: round1(box.left - rect.left),
          dy: round1(box.top - rect.top),
          w: round1(rect.width),
        };
        if (validElement(ref)) anchor.element = ref;
        // Also the text next to it, so the stroke can be shown on the live page too.
        return { anchor, quote: tieToText(anchor, cx, cy, box) };
      }
      let media = hit && hit.closest ? hit.closest(MEDIA) : null;
      while (media && media.parentElement && media.parentElement.closest("svg")) media = media.parentElement.closest("svg");
      if (media && media.localName === "picture") media = media.querySelector("img") || media;
      const rect = media ? media.getBoundingClientRect() : null;
      const ref = rect && rect.width > 0 ? {
        tag: wellFormed(media.localName),
        path: cssPath(media),
        src: cut(srcOf(media), 0, 2000),
        index: [...document.getElementsByTagName(media.localName)].indexOf(media),
        dx: round1(box.left - rect.left),
        dy: round1(box.top - rect.top),
        w: round1(rect.width),
      } : null;
      // An element the server would not take (a box too thin or too wide, no way to find
      // it again): tie the stroke to the text near it instead.
      if (ref && validElement(ref)) {
        anchor.element = ref;
        const alt = (media.getAttribute("alt") || media.getAttribute("aria-label") || media.getAttribute("title") || "").trim();
        quote = alt ? cut(`(picture) ${alt}`, 0, 300) : "";
        return { anchor, quote };
      }
      quote = tieToText(anchor, cx, cy, box);
    } finally {
      ui.root.classList.remove("probing");
    }
    return { anchor, quote };
  }

  // ---------- drawing ----------

  function pointOf(event, origin) {
    const pressure = drawing && drawing.pen && event.pressure > 0 ? event.pressure : 0.5;
    return [event.clientX - origin.left, event.clientY - origin.top, pressure];
  }

  const coalesced = (event) => (event.getCoalescedEvents ? event.getCoalescedEvents() : []);

  function addPoints(event) {
    const origin = ui.host.getBoundingClientRect();
    const events = coalesced(event);
    for (const item of events.length ? events : [event]) {
      const point = pointOf(item, origin);
      const last = drawing.points[drawing.points.length - 1];
      if (last && Math.hypot(point[0] - last[0], point[1] - last[1]) < 0.8) {
        if (drawing.pen) last[2] = Math.max(last[2], point[2]);
        continue;
      }
      drawing.points.push(point);
    }
    ui.livePath.setAttribute("d", linePath(drawing.points));
  }

  function startStroke(event) {
    drawing = { pointerId: event.pointerId, pen: event.pointerType === "pen", points: [] };
    ui.livePath.setAttribute("stroke", HEX[color]);
    ui.livePath.setAttribute("stroke-width", String(WIDTHS[widthName]));
    addPoints(event);
  }

  function finishStroke() {
    let points = drawing.points;
    drawing = null;
    ui.livePath.setAttribute("d", "");
    if (!points.length) return;
    if (points.length > MAX_POINTS) {
      const step = (points.length - 1) / (MAX_POINTS - 1);
      points = Array.from({ length: MAX_POINTS }, (_, i) => points[Math.round(i * step)]);
    }
    const docBox = bounds(points);
    const origin = ui.host.getBoundingClientRect();
    const box = {
      left: docBox.x0 + origin.left,
      top: docBox.y0 + origin.top,
      right: docBox.x1 + origin.left,
      bottom: docBox.y1 + origin.top,
    };
    const { anchor, quote } = anchorFor(box, origin);
    const local = points.map(([x, y, p]) => [x - docBox.x0, y - docBox.y0, p]);
    const stroke = addStroke(makeStroke({ color, width: WIDTHS[widthName], points: local, anchor, quote }));
    undo.push({ type: "add", key: stroke.key });
    updateBar();
    layout();
    save(stroke);
  }

  function hits(stroke, x, y) {
    const { place: at, box, points, width } = stroke;
    if (!at || at.hidden) return false;
    const lx = (x - at.x) / at.s;
    const ly = (y - at.y) / at.s;
    const reach = ERASER / at.s + width / 2;
    if (lx < box.x0 - reach || lx > box.x1 + reach || ly < box.y0 - reach || ly > box.y1 + reach) return false;
    if (points.length === 1) return Math.hypot(lx - points[0][0], ly - points[0][1]) <= reach + halfWidth(width, points[0][2]);
    for (let i = 1; i < points.length; i += 1) {
      if (segmentDistance(lx, ly, points[i - 1], points[i]) <= reach) return true;
    }
    return false;
  }

  function eraseAt(event) {
    const origin = ui.host.getBoundingClientRect();
    const x = event.clientX - origin.left;
    const y = event.clientY - origin.top;
    for (const stroke of [...strokes.values()]) {
      if (!hits(stroke, x, y)) continue;
      dropStroke(stroke);
      if (erasing) erasing.removed.push(stroke);
      forget(stroke);
    }
  }

  function showEraser(event) {
    if (!ui) return;
    if (!on || tool !== "eraser" || !event) {
      ui.eraser.setAttribute("r", "0");
      return;
    }
    const origin = ui.host.getBoundingClientRect();
    ui.eraser.setAttribute("cx", String(event.clientX - origin.left));
    ui.eraser.setAttribute("cy", String(event.clientY - origin.top));
    ui.eraser.setAttribute("r", String(ERASER));
  }

  function onDown(event) {
    if (!on || drawing || erasing) return;
    if (event.pointerType === "mouse" && event.button !== 0 && event.button !== 5) return;
    event.preventDefault();
    ui.layer.setPointerCapture(event.pointerId);
    if (tool === "eraser" || event.button === 5 || (event.buttons & 32)) {
      erasing = { pointerId: event.pointerId, removed: [] };
      eraseAt(event);
      return;
    }
    startStroke(event);
  }

  function onMove(event) {
    if (erasing && event.pointerId === erasing.pointerId) {
      const events = coalesced(event);
      for (const item of events.length ? events : [event]) eraseAt(item);
      showEraser(event);
      return;
    }
    if (drawing && event.pointerId === drawing.pointerId) addPoints(event);
    else showEraser(event);
  }

  function onUp(event) {
    if (erasing && event.pointerId === erasing.pointerId) {
      if (erasing.removed.length) {
        undo.push({ type: "erase", strokes: erasing.removed });
        updateBar();
      }
      erasing = null;
      report();
      return;
    }
    if (drawing && event.pointerId === drawing.pointerId) finishStroke();
  }

  function onCancel(event) {
    if (drawing && event.pointerId === drawing.pointerId) {
      drawing = null;
      ui.livePath.setAttribute("d", "");
    }
    if (erasing && event.pointerId === erasing.pointerId) onUp(event);
  }

  // The wheel still scrolls while drawing, also inside scrolling boxes of the page.
  function onWheel(event) {
    ui.root.classList.add("probing");
    const below = document.elementFromPoint(event.clientX, event.clientY);
    ui.root.classList.remove("probing");
    const root = document.scrollingElement || document.documentElement;
    for (let node = below; node && node !== root && node !== document.body; node = node.parentElement) {
      const style = getComputedStyle(node);
      const scrolls = (/(auto|scroll|overlay)/.test(style.overflowY) && node.scrollHeight > node.clientHeight) ||
        (/(auto|scroll|overlay)/.test(style.overflowX) && node.scrollWidth > node.clientWidth);
      if (!scrolls) continue;
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? node.clientHeight : 1;
      event.preventDefault();
      node.scrollBy(event.deltaX * unit, event.deltaY * unit);
      return;
    }
  }

  function onKey(event) {
    if (!on) return;
    if (event.key === "Escape") {
      event.preventDefault();
      setMode(false);
    } else if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === "z") {
      event.preventDefault();
      event.stopPropagation();
      undoLast();
    }
  }

  function undoLast() {
    const action = undo.pop();
    updateBar();
    if (!action) return;
    if (action.type === "add") {
      const stroke = strokes.get(action.key);
      if (stroke) {
        dropStroke(stroke);
        forget(stroke);
      }
    } else {
      for (const old of action.strokes) {
        const stroke = addStroke(makeStroke({ ...old, id: null, key: old.key }));
        save(stroke);
      }
      layout();
    }
    report();
  }

  // ---------- notes of text marks ----------

  function placeNotes(origin) {
    if (!ui) return;
    const tags = [];
    for (const item of noted) {
      const rects = item.range.getClientRects();
      const last = rects[rects.length - 1];
      if (!last || (!last.width && !last.height) || !item.range.startContainer.isConnected) continue;
      let tag = ui.noteTags.get(item.id);
      if (!tag) {
        tag = document.createElement("button");
        tag.className = "note-tag";
        tag.textContent = "note";
        tag.addEventListener("click", (event) => {
          event.stopPropagation();
          toggleNote(tag);
        });
        tag.addEventListener("mouseenter", () => showNote(tag));
        tag.addEventListener("mouseleave", () => {
          if (openNote !== tag || !tag.pinned) hideNote(tag);
        });
        ui.noteTags.set(item.id, tag);
      }
      tag.note = item.note;
      tag.style.setProperty("--tag", NOTE_HEX[item.color] || NOTE_HEX.yellow);
      tag.setAttribute("aria-label", `Your note: ${item.note}`);
      tag.pos = { x: round1(last.right - origin.left + 1), y: round1(last.top - origin.top - 12) };
      tag.style.transform = `translate(${tag.pos.x}px, ${tag.pos.y}px)`;
      tags.push(tag);
    }
    for (const [id, tag] of ui.noteTags) {
      if (!tags.includes(tag)) {
        if (openNote === tag) hideNote(tag);
        ui.noteTags.delete(id);
      }
    }
    // Only touch the list when it changed: moving a tag in the DOM would lose its hover.
    const current = [...ui.notes.children];
    if (current.length !== tags.length || current.some((tag, i) => tag !== tags[i])) ui.notes.replaceChildren(...tags);
    if (openNote) showNote(openNote, openNote.pinned);
  }

  function showNote(tag, pinned = false) {
    openNote = tag;
    tag.pinned = pinned;
    ui.bubble.textContent = tag.note;
    ui.bubble.hidden = false;
    if (tag.pos) ui.bubble.style.transform = `translate(${tag.pos.x}px, ${tag.pos.y + 32}px)`; // below the line
  }

  function hideNote(tag) {
    if (openNote !== tag) return;
    openNote = null;
    ui.bubble.hidden = true;
  }

  const closeNote = () => {
    if (openNote) hideNote(openNote);
  };

  function toggleNote(tag) {
    if (openNote === tag && tag.pinned) hideNote(tag);
    else showNote(tag, true);
  }

  // ---------- the toolbar ----------

  const CSS_TEXT = `
    :host { all: initial; }
    @media print { :host { display: none !important; } }
    .root { font: 500 13px/1.2 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #fff; }
    svg.ink { position: absolute; left: 0; top: 0; width: 1px; height: 1px; overflow: visible; pointer-events: none; }
    g.failed { opacity: .5; }
    g.failed path { stroke-dasharray: 7 5; fill-opacity: .25; }
    g.flash { filter: drop-shadow(0 0 3px #ff8c00) drop-shadow(0 0 6px #ff8c00); }
    .notes { position: absolute; left: 0; top: 0; width: 0; height: 0; }
    .note-tag { all: unset; position: absolute; left: 0; top: 0; box-sizing: border-box; cursor: pointer;
      pointer-events: auto; padding: 0 4px; border-radius: 4px; font: 600 9px/13px system-ui, sans-serif;
      color: #1f2328; background: var(--tag); box-shadow: 0 1px 3px rgba(0,0,0,.35); letter-spacing: .02em; }
    .note-tag:focus-visible { outline: 2px solid #1f6feb; }
    .bubble { position: absolute; left: 0; top: 0; max-width: 280px; padding: 8px 10px; border-radius: 8px;
      background: #fff; color: #1f2328; box-shadow: 0 4px 16px rgba(0,0,0,.25); white-space: pre-wrap;
      font: 400 13px/1.4 system-ui, sans-serif; pointer-events: auto; }
    .layer { position: fixed; inset: 0; pointer-events: auto; touch-action: none; cursor: crosshair; background: transparent; }
    .layer.eraser { cursor: cell; }
    .probing, .probing * { pointer-events: none !important; }
    [hidden] { display: none !important; }
    button { all: unset; box-sizing: border-box; cursor: pointer; }
    button:focus-visible { outline: 2px solid #fff; outline-offset: 1px; }
    .bar { position: fixed; top: 10px; left: 50%; transform: translateX(-50%); display: flex; align-items: center;
      gap: 4px; padding: 4px 6px; border-radius: 999px; background: #1f2328; box-shadow: 0 3px 14px rgba(0,0,0,.35);
      pointer-events: auto; max-width: calc(100vw - 20px); flex-wrap: wrap; justify-content: center; }
    .bar button { padding: 5px 9px; border-radius: 999px; white-space: nowrap; }
    .bar button:hover { background: rgba(255,255,255,.14); }
    .bar button[aria-pressed="true"] { background: rgba(255,255,255,.24); }
    .bar button:disabled { opacity: .4; cursor: default; background: none; }
    .bar .dot { width: 22px; height: 22px; padding: 0; border: 2px solid transparent; }
    .bar .dot[aria-pressed="true"] { border-color: #fff; background-clip: padding-box; }
    .bar .sep { width: 1px; height: 18px; background: rgba(255,255,255,.25); margin: 0 2px; }
    .bar .message { padding: 0 6px; max-width: 260px; font-weight: 400; }
    .bar .done { background: #1f6feb; font-weight: 600; }
    .bar .done:hover { background: #3b82f6; }
    .toggle { position: fixed; right: 0; top: 62%; padding: 8px 10px 8px 12px; border-radius: 999px 0 0 999px;
      background: #1f2328; color: #fff; box-shadow: 0 2px 10px rgba(0,0,0,.3); opacity: .55; pointer-events: auto;
      font: 600 13px/1 system-ui, sans-serif; }
    .toggle:hover, .toggle:focus-visible { opacity: 1; }
    .unsaved { position: fixed; right: 0; top: calc(62% + 42px); display: flex; align-items: center; gap: 8px;
      max-width: calc(100vw - 20px); padding: 6px 6px 6px 12px; border-radius: 999px 0 0 999px; background: #c92a2a;
      color: #fff; box-shadow: 0 2px 10px rgba(0,0,0,.3); pointer-events: auto; font: 600 12px/1.2 system-ui, sans-serif; }
    .unsaved button { padding: 4px 9px; border-radius: 999px; background: rgba(255,255,255,.22); }
    .unsaved button:hover { background: rgba(255,255,255,.35); }
    /* A finger or a stylus (the iPad page): buttons big enough to tap. */
    @media (pointer: coarse) {
      .bar button, .toggle { min-width: 44px; min-height: 44px; display: inline-flex; align-items: center; justify-content: center; }
      .bar .dot { width: 44px; height: 44px; border: 11px solid transparent; background-clip: content-box !important;
        box-shadow: inset 0 0 0 1px rgba(255,255,255,.45); }
      .bar .dot[aria-pressed="true"] { border-color: transparent; box-shadow: inset 0 0 0 3px #fff; }
      .unsaved button { min-height: 44px; }
      .note-tag::after { content: ""; position: absolute; inset: -14px -10px; }
      .layer { -webkit-user-select: none; user-select: none; -webkit-touch-callout: none; }
    }
  `;

  function el(tag, props = {}, ...children) {
    const element = Object.assign(document.createElement(tag), props);
    element.append(...children);
    return element;
  }

  function buildUi() {
    const host = document.createElement("study-companion-ink");
    for (const [name, value] of [["all", "initial"], ["position", "absolute"], ["left", "0"], ["top", "0"],
      ["width", "0"], ["height", "0"], ["overflow", "visible"], ["pointer-events", "none"],
      ["z-index", "2147483646"], ["display", "block"]]) host.style.setProperty(name, value, "important");
    const shadow = host.attachShadow({ mode: "closed" });
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(CSS_TEXT);
      shadow.adoptedStyleSheets = [sheet];
    } catch {
      shadow.append(el("style", { textContent: CSS_TEXT }));
    }
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "ink");
    svg.setAttribute("aria-hidden", "true");
    const defs = document.createElementNS(SVG, "defs");
    const strokesGroup = document.createElementNS(SVG, "g");
    const live = document.createElementNS(SVG, "g");
    const livePath = document.createElementNS(SVG, "path");
    for (const [name, value] of [["fill", "none"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"]]) {
      livePath.setAttribute(name, value);
      strokesGroup.setAttribute(name, value);
    }
    const eraser = document.createElementNS(SVG, "circle");
    eraser.setAttribute("r", "0");
    eraser.setAttribute("fill", "rgba(255,255,255,.4)");
    eraser.setAttribute("stroke", "#555");
    eraser.setAttribute("stroke-width", "1");
    live.append(livePath, eraser);
    svg.append(defs, strokesGroup, live);

    const notes = el("div", { className: "notes" });
    const bubble = el("div", { className: "bubble", hidden: true });
    bubble.setAttribute("role", "note");
    const layer = el("div", { className: "layer", hidden: true });
    layer.addEventListener("pointerdown", onDown);
    layer.addEventListener("pointermove", onMove);
    layer.addEventListener("pointerup", onUp);
    layer.addEventListener("pointercancel", onCancel);
    layer.addEventListener("pointerleave", () => showEraser(null));
    layer.addEventListener("wheel", onWheel, { passive: false });
    layer.addEventListener("contextmenu", (event) => event.preventDefault());

    const bar = el("div", { className: "bar", hidden: true });
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Study Companion pen");
    const pen = el("button", { textContent: "✎ Pen", title: "Draw" });
    pen.addEventListener("click", () => setTool("pen"));
    const rubber = el("button", { textContent: "Eraser", title: "Rub out whole strokes" });
    rubber.addEventListener("click", () => setTool("eraser"));
    const dots = COLORS.map((name) => {
      const dot = el("button", { className: "dot", title: `Ink: ${name}` });
      dot.style.background = HEX[name];
      dot.setAttribute("aria-label", `Ink colour ${name}`);
      dot.addEventListener("click", () => {
        color = name;
        chrome.storage.local.set({ inkColor: name }).catch(() => {});
        setTool("pen");
      });
      return dot;
    });
    const widths = Object.keys(WIDTHS).map((name) => {
      const button = el("button", { textContent: name === "fine" ? "Fine" : "Bold", title: `${name === "fine" ? "Fine" : "Bold"} line` });
      button.addEventListener("click", () => {
        widthName = name;
        chrome.storage.local.set({ inkWidth: name }).catch(() => {});
        setTool("pen");
      });
      return button;
    });
    const back = el("button", { textContent: "↶ Undo", title: "Undo (Ctrl+Z)" });
    back.addEventListener("click", undoLast);
    const message = el("span", { className: "message", hidden: true });
    const again = el("button", { textContent: "Retry", hidden: true });
    again.addEventListener("click", retry);
    const done = el("button", { className: "done", textContent: "Done", title: "Stop drawing (Esc)" });
    done.addEventListener("click", () => setMode(false));
    const sep = () => el("span", { className: "sep" });
    bar.append(pen, rubber, sep(), ...dots, sep(), ...widths, sep(), back, message, again, done);

    const where = SURFACE === "copy" ? "this copy" : "this page";
    const toggle = el("button", { className: "toggle", textContent: "✎", title: `Draw on ${where} (Study Companion)`, hidden: true });
    toggle.setAttribute("aria-label", `Draw on ${where}`);
    toggle.addEventListener("click", () => setMode(true));

    // Strokes the mini PC has not taken: shown whether draw mode is on or off.
    const warning = el("div", { className: "unsaved", hidden: true });
    warning.setAttribute("role", "alert");
    const warningText = el("span");
    const warningRetry = el("button", { textContent: "Try again", title: "Save the strokes again" });
    warningRetry.addEventListener("click", retry);
    warning.append(warningText, warningRetry);

    const root = el("div", { className: "root" });
    root.append(svg, notes, bubble, layer, bar, toggle, warning);
    shadow.append(root);
    document.documentElement.append(host);
    document.addEventListener("click", closeNote);
    return {
      host, root, svg, defs, strokes: strokesGroup, livePath, eraser, notes, bubble, noteTags: new Map(),
      layer, bar, toggle, message, again, back, pen, rubber, dots, widths, warning, warningText,
    };
  }

  function updateBar() {
    if (!ui) return;
    ui.pen.setAttribute("aria-pressed", String(tool === "pen"));
    ui.rubber.setAttribute("aria-pressed", String(tool === "eraser"));
    ui.dots.forEach((dot, i) => dot.setAttribute("aria-pressed", String(tool === "pen" && COLORS[i] === color)));
    ui.widths.forEach((button, i) => button.setAttribute("aria-pressed", String(Object.keys(WIDTHS)[i] === widthName)));
    ui.back.disabled = !undo.length;
    ui.layer.classList.toggle("eraser", tool === "eraser");
    ui.bar.hidden = !on;
    ui.layer.hidden = !on;
    ui.toggle.hidden = on || !session;
  }

  function showMessage(text, canRetry = false) {
    if (!ui) return;
    ui.message.textContent = text;
    ui.message.hidden = !text;
    ui.again.hidden = !canRetry;
  }

  function setTool(name) {
    tool = name;
    showEraser(null);
    updateBar();
  }

  function setMode(value) {
    const next = Boolean(value && session);
    if (next && !ui) ui = buildUi();
    if (!next && drawing) {
      drawing = null;
      ui.livePath.setAttribute("d", "");
    }
    if (!next) erasing = null;
    const changed = next !== on;
    on = next;
    if (on) {
      const selection = getSelection();
      if (selection) selection.removeAllRanges();
    }
    showEraser(null);
    updateBar();
    if (changed && alive()) chrome.runtime.sendMessage({ type: "ink:state", on }).catch(() => {});
    return on;
  }

  // ---------- following the page ----------

  const onResize = () => queueLayout();
  const onScroll = (event) => {
    const target = event.target;
    if (target === document || target === document.documentElement || target === document.scrollingElement) {
      if (followScroll) queueLayout();
    } else if (strokes.size || noted.length) {
      queueLayout();
    }
  };
  const onLoad = (event) => {
    if (event.target && event.target.localName && /^(img|video|iframe|link)$/.test(event.target.localName)) pageChanged();
  };

  function watch(active) {
    if (active && !observer) {
      observer = new MutationObserver(pageChanged);
      observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
      resizer = new ResizeObserver(() => pageChanged());
      resizer.observe(document.documentElement);
      if (document.body) resizer.observe(document.body);
      addEventListener("resize", onResize);
      addEventListener("scroll", onScroll, true);
      document.addEventListener("load", onLoad, true);
      document.addEventListener("keydown", onKey, true);
      if (document.fonts) document.fonts.addEventListener("loadingdone", pageChanged);
    } else if (!active && observer) {
      observer.disconnect();
      resizer.disconnect();
      observer = null;
      resizer = null;
      removeEventListener("resize", onResize);
      removeEventListener("scroll", onScroll, true);
      document.removeEventListener("load", onLoad, true);
      document.removeEventListener("keydown", onKey, true);
      if (document.fonts) document.fonts.removeEventListener("loadingdone", pageChanged);
    }
  }

  // ---------- talking to marks.js and the panel ----------

  // marks.js loaded the session's marks again (or added one): bring the strokes in line.
  function sync() {
    if (!alive()) return teardown();
    const api = marksApi();
    if (!api) return;
    const snap = api.snapshot();
    const sameSession = (snap.session && snap.session.id) === (session && session.id);
    session = snap.session || null;
    if (!sameSession) {
      for (const stroke of [...strokes.values()]) dropStroke(stroke);
      undo.length = 0;
      if (on) setMode(false);
    }
    // This surface's strokes, and the other one's that may be tied to text here.
    const inkMarks = (session ? snap.marks : []).filter((mark) => mark.kind === "ink" && mark.anchor &&
      ((mark.anchor.surface || "page") === SURFACE || Boolean(mark.anchor.text)));
    const wanted = new Map(inkMarks.map((mark) => [mark.id, mark]));
    const known = new Set();
    for (const stroke of [...strokes.values()]) {
      if (stroke.id == null) continue; // still being saved, or not saved
      known.add(stroke.id);
      const mark = wanted.get(stroke.id);
      if (!mark && Date.now() - stroke.savedAt > 5000) dropStroke(stroke); // deleted elsewhere
      else if (mark && mark.color !== stroke.color) {
        stroke.color = mark.color;
        if (ui) render(stroke);
      }
    }
    for (const mark of inkMarks) {
      if (known.has(mark.id)) continue;
      const stroke = fromMark(mark);
      if (stroke) addStroke(stroke);
    }
    noted = session ? snap.noted : [];
    if (session && !ui) {
      ui = buildUi();
      for (const stroke of strokes.values()) render(stroke);
    }
    indexDirty = true;
    watch(Boolean(session));
    updateBar();
    if (ui) layout();
  }

  function state() {
    const list = [...strokes.values()].filter((stroke) => stroke.id != null && !stroke.erased);
    return {
      sessionId: session ? session.id : null,
      on,
      strokes: list.map((stroke) => ({
        id: stroke.id,
        surface: stroke.surface, // where it was drawn; another than here: shown by its text, or hidden
        hidden: Boolean(stroke.place && stroke.place.hidden),
        approx: Boolean(stroke.place && stroke.place.approx),
        x: stroke.place ? round1(stroke.place.x) : null,
        y: stroke.place ? round1(stroke.place.y) : null,
        s: stroke.place ? Math.round(stroke.place.s * 1000) / 1000 : null,
        pressure: stroke.pressure,
      })),
      unsaved: unsavedCount(),
      saving: savingCount(),
      error: ([...strokes.values()].find((stroke) => stroke.state === "failed") || {}).error || "",
    };
  }

  // Tell the side panel when what it shows would change (not when strokes only move).
  function report() {
    warn();
    const now0 = state();
    now0.strokes = now0.strokes.map((stroke) => `${stroke.id}${stroke.hidden ? "h" : ""}${stroke.approx ? "a" : ""}`);
    const now = JSON.stringify(now0);
    if (now === reported || !alive()) return;
    reported = now;
    chrome.runtime.sendMessage({ type: "marks:painted" }).catch(() => {});
  }

  // Strokes not saved yet must not go unnoticed: a warning on the page (with draw mode on
  // or off), and the browser asks before the page is left while any are unsaved or still
  // being saved. A save under way finishes even if the page closes: the worker makes it.
  const onBeforeUnload = (event) => {
    event.preventDefault();
    event.returnValue = "";
  };
  let guarding = false;

  function warn() {
    const failed = unsavedCount();
    const busy = failed + savingCount() > 0;
    if (busy !== guarding) {
      guarding = busy;
      if (busy) addEventListener("beforeunload", onBeforeUnload);
      else removeEventListener("beforeunload", onBeforeUnload);
    }
    if (!ui) return;
    ui.warning.hidden = !failed;
    if (!failed) return;
    ui.warningText.textContent = `${failed} stroke${failed === 1 ? "" : "s"} not saved`;
    ui.warning.title = state().error;
  }

  // Scroll to these strokes and make them glow for a moment.
  function reveal(ids) {
    const list = [...strokes.values()].filter((stroke) => ids.includes(stroke.id));
    if (!list.length) return false;
    const first = list[0];
    const tied = (first.range && first.range.startContainer.parentElement) || first.element;
    if (tied) tied.scrollIntoView({ block: "nearest" });
    layout();
    const shown = list.filter((stroke) => stroke.place && !stroke.place.hidden);
    if (!shown.length) return false;
    let top = Infinity;
    let bottom = -Infinity;
    for (const stroke of shown) {
      top = Math.min(top, stroke.place.y + stroke.box.y0 * stroke.place.s);
      bottom = Math.max(bottom, stroke.place.y + stroke.box.y1 * stroke.place.s);
    }
    const origin = ui.host.getBoundingClientRect();
    const middle = (top + bottom) / 2 + origin.top;
    scrollBy({ top: middle - innerHeight / 2, behavior: "smooth" });
    for (const stroke of shown) stroke.outer.classList.add("flash");
    setTimeout(() => {
      for (const stroke of shown) if (stroke.outer) stroke.outer.classList.remove("flash");
    }, 2200);
    return true;
  }

  const onMessage = (message, _sender, sendResponse) => {
    if (!message || message.type !== "ink:mode") return false;
    if (message.sessionId && (!session || message.sessionId !== session.id)) return false; // another copy's
    if (!session) {
      sendResponse({ ok: false, error: "This page has no study session yet. Reload the page and try again." });
      return false;
    }
    sendResponse({ ok: true, on: setMode(message.on === undefined ? !on : message.on) });
    return false;
  };

  function teardown() {
    watch(false);
    if (guarding) removeEventListener("beforeunload", onBeforeUnload);
    guarding = false;
    clearTimeout(layoutTimer);
    document.removeEventListener("click", closeNote);
    if (ui) ui.host.remove();
    ui = null;
    strokes.clear();
    session = null;
    on = false;
    try {
      chrome.runtime.onMessage.removeListener(onMessage);
    } catch {}
    if (globalThis[KEY] === api) delete globalThis[KEY];
  }

  // What marks.js and the side panel (through chrome.scripting.executeScript) call.
  const api = { alive, sync, state, reveal, teardown, setMode, retry };
  globalThis[KEY] = api;
  chrome.runtime.onMessage.addListener(onMessage);
  chrome.storage.local.get(["inkColor", "inkWidth"]).then((stored) => {
    if (COLORS.includes(stored.inkColor)) color = stored.inkColor;
    if (stored.inkWidth in WIDTHS) widthName = stored.inkWidth;
    updateBar();
  }).catch(() => {});
  if (marksApi()) sync(); // marks.js was here first (the panel injected this script)
})();
