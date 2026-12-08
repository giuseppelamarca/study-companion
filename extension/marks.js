// Marks on the page being studied. Declared in manifest.json for every frame of every
// page, but it stays idle unless the page has a study session: it asks the background
// worker once (which answers from a cached list of studied addresses) and only then
// listens for selections. The panel also injects it into tabs that were open before the
// extension was installed or reloaded.
//
// Marks are painted with the CSS Custom Highlight API, so the page's own DOM is never
// changed. The only element added is the small "Mark" button, in a closed shadow root
// outside <body>. A mark is found again by its quoted text plus the text just before and
// after it, in a whitespace-normalised copy of the page text.
//
// Ink (pen strokes) is drawn by ink.js in the top frame. This script loads all of the
// session's marks and hands ink.js the strokes, the text marks that have a note, and the
// page-text helpers, through the object it leaves on globalThis.

(() => {
  const KEY = "__studyCompanionMarks";
  const previous = globalThis[KEY];
  if (previous && previous.alive()) return; // already running in this frame
  if (previous) previous.teardown(); // left from before the extension was reloaded

  const COLORS = ["yellow", "green", "blue", "pink"];
  const SWATCH = { yellow: "#ffd400", green: "#3cc86e", blue: "#4696ff", pink: "#ff5aaa" };
  const CONTEXT = 64; // characters kept before and after a mark
  const MAX_QUOTE = 5000;
  const SKIP = new Set(["script", "style", "noscript", "template", "textarea", "select", "option"]);
  const BLOCKS = new Set([
    "address", "article", "aside", "blockquote", "body", "caption", "dd", "details", "dialog",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
  ]);
  const CAN_PAINT = typeof CSS !== "undefined" && "highlights" in CSS && typeof Highlight === "function";
  const FOCUS = "study-companion-focus";

  let session = null; // { id } when this page has a study session
  let marks = []; // as the server sends them
  let ranges = new Map(); // mark id -> Range on the page
  let positions = new Map(); // mark id -> offset in the page text (for the panel's order)
  let painted = new Map(); // highlight name -> the Highlight this script set
  let lastColor = "yellow";
  let loadSeq = 0;
  let observer = null;
  let checkTimer = null;
  let focusTimer = null;
  let listening = false;
  let reported = "";
  let toolbar = null; // { host, bar, pending: Range, busy }

  const alive = () => {
    try {
      return Boolean(chrome.runtime && chrome.runtime.id);
    } catch {
      return false;
    }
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

  // ---------- the page text ----------

  // JavaScript's \s, one character at a time.
  function isSpace(code) {
    return (code >= 9 && code <= 13) || code === 32 || code === 160 || code === 0x1680 ||
      (code >= 0x2000 && code <= 0x200a) || code === 0x2028 || code === 0x2029 ||
      code === 0x202f || code === 0x205f || code === 0x3000 || code === 0xfeff;
  }
  const normalize = (value) => String(value || "").replace(/\s+/g, " ");

  // Strings go to the server as UTF-8, which has no room for half an emoji: a cut never
  // falls between the two halves of a surrogate pair, and a lone half becomes U+FFFD.
  const LONE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g;
  const wellFormed = (value) => String(value).replace(LONE, "\ufffd");
  const splits = (text, at) => at > 0 && at < text.length &&
    /[\udc00-\udfff]/.test(text[at]) && /[\ud800-\udbff]/.test(text[at - 1]);
  function cut(text, from, to = text.length) {
    let a = Math.min(text.length, Math.max(0, from));
    let b = Math.min(text.length, Math.max(0, to));
    if (splits(text, a)) a += 1;
    if (splits(text, b)) b -= 1;
    return a < b ? wellFormed(text.slice(a, b)) : "";
  }

  // The visible text of the page as one string with every run of whitespace turned into
  // one space, and a space between blocks (paragraphs, list items, cells, <br>). For each
  // text node, `starts[i]` is where its character i lands in that string.
  function buildIndex() {
    const root = document.body || document.documentElement;
    const entries = [];
    const byNode = new Map();
    const blockOf = new Map();
    const parts = [];
    let length = 0;
    let lastSpace = true;
    let lastBlock;
    let lineBreak = false;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
        if (SKIP.has(node.localName) || node.hasAttribute("data-study-skip")) return NodeFilter.FILTER_REJECT; // the copy viewer's own bar
        return node.localName === "br" ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      },
    });
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType !== Node.TEXT_NODE) {
        lineBreak = true; // <br>
        continue;
      }
      const data = node.data;
      if (!data) continue;
      const parent = node.parentElement;
      let block = blockOf.get(parent);
      if (block === undefined) {
        block = parent;
        while (block && block !== root && !BLOCKS.has(block.localName)) block = block.parentElement;
        blockOf.set(parent, block);
      }
      if ((block !== lastBlock || lineBreak) && !lastSpace) {
        parts.push(" ");
        length += 1;
        lastSpace = true;
      }
      lastBlock = block;
      lineBreak = false;
      const starts = new Uint32Array(data.length + 1);
      let run = "";
      for (let i = 0; i < data.length; i += 1) {
        starts[i] = length;
        if (isSpace(data.charCodeAt(i))) {
          if (!lastSpace) {
            run += " ";
            length += 1;
            lastSpace = true;
          }
        } else {
          run += data[i];
          length += 1;
          lastSpace = false;
        }
      }
      starts[data.length] = length;
      parts.push(run);
      const entry = { node, starts, end: length };
      entries.push(entry);
      byNode.set(node, entry);
    }
    return { root, text: parts.join(""), entries, byNode };
  }

  // A DOM boundary point (as in a Range) -> an offset in the page text.
  function offsetOf(index, container, offset) {
    if (container.nodeType === Node.TEXT_NODE) {
      const entry = index.byNode.get(container);
      if (entry) return entry.starts[Math.min(offset, entry.starts.length - 1)];
      return offsetFrom(index, nodeAfter(container));
    }
    return offsetFrom(index, container.childNodes[offset] || nodeAfter(container));
  }

  function nodeAfter(node) {
    while (node && !node.nextSibling) node = node.parentNode;
    return node ? node.nextSibling : null;
  }

  // The first indexed text at or after `node`.
  function offsetFrom(index, node) {
    if (!node || !index.root.contains(node)) return index.text.length;
    const walker = document.createTreeWalker(index.root, NodeFilter.SHOW_TEXT);
    walker.currentNode = node;
    let current = node.nodeType === Node.TEXT_NODE ? node : walker.nextNode();
    while (current && !index.byNode.has(current)) current = walker.nextNode();
    return current ? index.byNode.get(current).starts[0] : index.text.length;
  }

  // The text node and offset of the (non-space) character at page-text offset p.
  function pointAt(index, p) {
    const { entries } = index;
    let lo = 0;
    let hi = entries.length - 1;
    let found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (entries[mid].end > p) {
        found = mid;
        hi = mid - 1;
      } else {
        lo = mid + 1;
      }
    }
    if (found < 0) return null;
    const { node, starts } = entries[found];
    const size = node.data.length;
    lo = 0;
    hi = size;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (starts[mid] < p) lo = mid + 1;
      else hi = mid;
    }
    while (lo < size && isSpace(node.data.charCodeAt(lo))) lo += 1; // collapsed spaces
    return lo < size ? { node, offset: lo } : null;
  }

  function rangeFor(index, start, end) {
    const first = pointAt(index, start);
    const last = pointAt(index, end - 1);
    if (!first || !last) return null;
    const range = document.createRange();
    range.setStart(first.node, first.offset);
    range.setEnd(last.node, last.offset + 1);
    return range;
  }

  const sharedTail = (a, b) => {
    let n = 0;
    while (n < a.length && n < b.length && a[a.length - 1 - n] === b[b.length - 1 - n]) n += 1;
    return n;
  };
  const sharedHead = (a, b) => {
    let n = 0;
    while (n < a.length && n < b.length && a[n] === b[n]) n += 1;
    return n;
  };

  // Where the mark's quote is in the page text: of all the places it appears, the one
  // whose surroundings best match the text saved before and after it. -1 if nowhere.
  function locate(index, mark) {
    const exact = normalize(mark.quote).trim();
    if (!exact) return -1;
    const prefix = normalize(mark.anchor && mark.anchor.prefix);
    const suffix = normalize(mark.anchor && mark.anchor.suffix);
    const text = index.text;
    let best = -1;
    let bestScore = -1;
    for (let at = text.indexOf(exact), tries = 0; at !== -1 && tries < 2000; tries += 1) {
      const before = text.slice(Math.max(0, at - prefix.length), at);
      const after = text.slice(at + exact.length, at + exact.length + suffix.length);
      const score = sharedTail(before, prefix) + sharedHead(after, suffix);
      if (score > bestScore) {
        best = at;
        bestScore = score;
        if (score === prefix.length + suffix.length) break;
      }
      at = text.indexOf(exact, at + 1);
    }
    return best;
  }

  // The selection as a mark: the quote and the text around it.
  function describe(range) {
    const index = buildIndex();
    let start = offsetOf(index, range.startContainer, range.startOffset);
    let end = offsetOf(index, range.endContainer, range.endOffset);
    while (start < end && index.text[start] === " ") start += 1;
    while (end > start && index.text[end - 1] === " ") end -= 1;
    if (end <= start) return null;
    if (splits(index.text, start)) start -= 1; // take the whole emoji
    if (splits(index.text, end)) end += 1;
    return {
      index,
      start,
      end,
      quote: wellFormed(index.text.slice(start, end)),
      anchor: {
        prefix: cut(index.text, start - CONTEXT, start),
        suffix: cut(index.text, end, end + CONTEXT),
      },
    };
  }

  // ---------- painting ----------

  function setHighlight(name, rangeList, priority = 0) {
    if (!CAN_PAINT) return;
    const mine = painted.get(name);
    if (!rangeList.length) {
      if (mine && CSS.highlights.get(name) === mine) CSS.highlights.delete(name);
      painted.delete(name);
      return;
    }
    const highlight = new Highlight(...rangeList);
    highlight.priority = priority;
    CSS.highlights.set(name, highlight);
    painted.set(name, highlight);
  }

  function paint() {
    const groups = Object.fromEntries(COLORS.map((color) => [color, []]));
    for (const mark of marks) {
      const range = ranges.get(mark.id);
      if (range) (groups[mark.color] || groups.yellow).push(range);
    }
    for (const color of COLORS) setHighlight(`study-companion-${color}`, groups[color]);
  }

  function anchorAll() {
    ranges = new Map();
    positions = new Map();
    const textMarks = marks.filter((mark) => mark.kind === "text");
    if (textMarks.length) {
      const index = buildIndex();
      for (const mark of textMarks) {
        const at = locate(index, mark);
        if (at < 0) continue;
        const range = rangeFor(index, at, at + normalize(mark.quote).trim().length);
        if (!range) continue;
        ranges.set(mark.id, range);
        positions.set(mark.id, at);
      }
    }
    paint();
    report();
    inkSync();
  }

  // Tell ink.js (top frame only) that the session or its marks changed.
  function inkSync() {
    const ink = globalThis.__studyCompanionInk;
    if (ink && ink.alive()) ink.sync();
  }

  const squash = (value) => String(value || "").replace(/\s+/g, "");

  // Pages change after loading (late content, single-page apps): look again when a mark
  // is missing or its passage was replaced. At most about once a second.
  function checkMarks() {
    checkTimer = null;
    if (!alive()) return teardown();
    const stale = marks.some((mark) => {
      if (mark.kind !== "text") return false;
      const range = ranges.get(mark.id);
      return !range || range.collapsed || !range.startContainer.isConnected ||
        !range.endContainer.isConnected || squash(range.toString()) !== squash(mark.quote);
    });
    if (stale) anchorAll();
  }

  function watch(on) {
    if (on && !observer) {
      observer = new MutationObserver(() => {
        if (!checkTimer) checkTimer = setTimeout(checkMarks, 1200);
      });
      observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    } else if (!on && observer) {
      observer.disconnect();
      observer = null;
      clearTimeout(checkTimer);
      checkTimer = null;
    }
  }

  function state() {
    const found = [...positions.entries()].sort((a, b) => a[1] - b[1]).map(([id]) => id);
    return { sessionId: session ? session.id : null, found, painted: CAN_PAINT };
  }

  // Tell the side panel (if it is open) that what is found on the page changed.
  function report() {
    const now = JSON.stringify(state());
    if (now === reported || !alive()) return;
    reported = now;
    chrome.runtime.sendMessage({ type: "marks:painted" }).catch(() => {});
  }

  function reveal(id) {
    let range = ranges.get(id);
    if (range && (range.collapsed || !range.startContainer.isConnected)) {
      anchorAll();
      range = ranges.get(id);
    }
    if (!range) return false;
    const element = range.startContainer.parentElement;
    if (element) element.scrollIntoView({ block: "nearest" }); // inside scrolling boxes
    const rect = range.getBoundingClientRect();
    window.scrollBy({ top: rect.top - (innerHeight - rect.height) / 2, behavior: "smooth" });
    setHighlight(FOCUS, [range], 1);
    clearTimeout(focusTimer);
    focusTimer = setTimeout(() => setHighlight(FOCUS, []), 2200);
    return true;
  }

  // ---------- loading ----------

  async function load(fresh = false) {
    const seq = (loadSeq += 1);
    let reply;
    try {
      reply = await send({ type: "marks:load", fresh });
    } catch {
      return; // not set up, or the mini PC is unreachable: stay idle
    }
    if (seq !== loadSeq) return; // a newer load is on its way
    session = reply.session || null;
    marks = session ? reply.marks || [] : [];
    listen(Boolean(session));
    watch(Boolean(session && marks.some((mark) => mark.kind === "text")));
    if (!session) hide();
    anchorAll(); // tells ink.js too
  }

  // ---------- the Mark button ----------

  const TOOLBAR_CSS = `
    :host { all: initial; }
    .bar { display: flex; align-items: center; gap: 4px; padding: 4px; border-radius: 999px;
      background: #1f2328; color: #fff; box-shadow: 0 3px 12px rgba(0,0,0,.3);
      font: 600 13px/1.2 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
    button { all: unset; box-sizing: border-box; cursor: pointer; border-radius: 999px; }
    button:focus-visible { outline: 2px solid #fff; outline-offset: 1px; }
    .mark { display: flex; align-items: center; gap: 6px; padding: 5px 10px 5px 7px; }
    .mark:hover { background: rgba(255,255,255,.14); }
    .dot { width: 14px; height: 14px; border-radius: 50%; box-shadow: inset 0 0 0 2px rgba(255,255,255,.75); }
    .swatch { width: 20px; height: 20px; border: 2px solid transparent; }
    .swatch:hover, .swatch.current { border-color: #fff; }
    .message { padding: 5px 10px; font-weight: 500; max-width: 280px; }
    /* A finger or a stylus (the iPad page): buttons big enough to tap. */
    @media (pointer: coarse) {
      .mark { min-height: 44px; padding: 5px 14px 5px 10px; }
      .swatch { width: 44px; height: 44px; border-width: 10px; background-clip: content-box !important; }
      .swatch:hover, .swatch.current { border-color: transparent; box-shadow: inset 0 0 0 3px #fff; }
    }
  `;

  function buildToolbar() {
    const host = document.createElement("study-companion-marker");
    for (const [name, value] of [["all", "initial"], ["position", "fixed"], ["z-index", "2147483647"],
      ["top", "0"], ["left", "0"], ["display", "none"]]) host.style.setProperty(name, value, "important");
    const shadow = host.attachShadow({ mode: "closed" });
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(TOOLBAR_CSS);
      shadow.adoptedStyleSheets = [sheet];
    } catch {
      const style = document.createElement("style");
      style.textContent = TOOLBAR_CSS;
      shadow.append(style);
    }
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Study Companion");
    shadow.append(bar);
    // Keep the page's selection when a button is pressed.
    bar.addEventListener("mousedown", (event) => event.preventDefault());
    document.documentElement.append(host);
    return { host, bar, pending: null, busy: false };
  }

  function fillButtons() {
    const { bar } = toolbar;
    const mark = document.createElement("button");
    mark.className = "mark";
    mark.title = `Mark this passage (${lastColor})`;
    const dot = document.createElement("span");
    dot.className = "dot";
    dot.style.background = SWATCH[lastColor];
    mark.append(dot, document.createTextNode("Mark"));
    mark.addEventListener("click", () => markPending(lastColor));
    const swatches = COLORS.map((color) => {
      const swatch = document.createElement("button");
      swatch.className = "swatch" + (color === lastColor ? " current" : "");
      swatch.style.background = SWATCH[color];
      swatch.title = `Mark in ${color}`;
      swatch.setAttribute("aria-label", `Mark in ${color}`);
      swatch.addEventListener("click", () => markPending(color));
      return swatch;
    });
    bar.replaceChildren(mark, ...swatches);
  }

  function showMessage(text) {
    const message = document.createElement("span");
    message.className = "message";
    message.textContent = text;
    toolbar.bar.replaceChildren(message);
    place();
  }

  function lastRect(range) {
    const rects = range.getClientRects();
    return rects.length ? rects[rects.length - 1] : range.getBoundingClientRect();
  }

  function place() {
    if (!toolbar || !toolbar.pending || toolbar.host.style.display === "none") return;
    const rect = lastRect(toolbar.pending);
    const box = toolbar.bar.getBoundingClientRect();
    // Below the selection; on a touch screen far enough to leave its lower handle free.
    const gap = matchMedia("(pointer: coarse)").matches ? 28 : 8;
    let top = rect.bottom + gap;
    if (top + box.height > innerHeight - 4) top = Math.max(4, rect.top - box.height - gap);
    const left = Math.min(Math.max(4, rect.right - box.width / 2), Math.max(4, innerWidth - box.width - 4));
    toolbar.host.style.setProperty("transform", `translate(${Math.round(left)}px, ${Math.round(top)}px)`, "important");
  }

  function show(range) {
    if (!toolbar) toolbar = buildToolbar();
    toolbar.pending = range;
    fillButtons();
    toolbar.host.style.setProperty("display", "block", "important");
    place();
  }

  function hide() {
    if (!toolbar || toolbar.busy) return;
    toolbar.host.style.setProperty("display", "none", "important");
    toolbar.pending = null;
  }

  function insideEditable(node) {
    const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    return Boolean(element && (element.isContentEditable || element.closest("input, textarea, select")));
  }

  function considerSelection() {
    if (!session || (toolbar && toolbar.busy)) return;
    if (!alive()) return teardown();
    const selection = getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return hide();
    const range = selection.getRangeAt(0);
    const root = document.body || document.documentElement;
    if (!root.contains(range.commonAncestorContainer) || insideEditable(range.commonAncestorContainer)) return hide();
    if (!selection.toString().trim()) return hide();
    show(range.cloneRange());
  }

  async function markPending(color) {
    if (!toolbar || !toolbar.pending || toolbar.busy) return;
    const described = describe(toolbar.pending);
    // The server trims a few control characters JavaScript does not count as space.
    if (!described || !described.quote.replace(/[\s\x1c-\x1f\x85]/g, "")) return showMessage("Nothing to mark here.");
    if (described.quote.length > MAX_QUOTE) return showMessage("Too long to mark: select a shorter passage.");
    lastColor = color;
    chrome.storage.local.set({ markColor: color }).catch(() => {});
    toolbar.busy = true;
    showMessage("Saving…");
    try {
      const { mark } = await send({
        type: "marks:add",
        mark: { kind: "text", quote: described.quote, anchor: described.anchor, color },
      });
      marks.push(mark);
      const range = rangeFor(described.index, described.start, described.end);
      if (range) {
        ranges.set(mark.id, range);
        positions.set(mark.id, described.start);
      }
      paint();
      report();
      watch(true);
      inkSync();
      toolbar.busy = false;
      const selection = getSelection();
      if (selection) selection.removeAllRanges();
      hide();
    } catch (error) {
      showMessage(`Not saved: ${error.message}`);
      setTimeout(() => {
        if (toolbar) toolbar.busy = false;
        hide();
      }, 3500);
    }
  }

  const fromToolbar = (event) => Boolean(toolbar && event.composedPath().includes(toolbar.host));
  const onPointerUp = (event) => {
    if (!fromToolbar(event)) setTimeout(considerSelection, 0);
  };
  const onKeyUp = (event) => {
    if (event.key === "Escape") hide();
    else if (event.shiftKey || event.key === "Shift") considerSelection();
  };
  const onSelectionChange = () => {
    const selection = getSelection();
    if (toolbar && !toolbar.busy && (!selection || selection.isCollapsed)) hide();
  };
  let placing = false;
  const onScroll = () => {
    if (placing) return;
    placing = true;
    requestAnimationFrame(() => {
      placing = false;
      place();
    });
  };

  function listen(on) {
    if (on === listening) return;
    listening = on;
    const method = on ? "addEventListener" : "removeEventListener";
    document[method]("mouseup", onPointerUp, true);
    document[method]("keyup", onKeyUp, true);
    document[method]("selectionchange", onSelectionChange);
    window[method]("scroll", onScroll, true);
    window[method]("resize", onScroll);
  }

  // ---------- wiring ----------

  const onMessage = (message) => {
    if (message && message.type === "marks:refresh") load(Boolean(message.fresh));
  };

  function teardown() {
    listen(false);
    watch(false);
    clearTimeout(focusTimer);
    for (const [name, highlight] of painted) {
      try {
        if (CSS.highlights.get(name) === highlight) CSS.highlights.delete(name);
      } catch {}
    }
    painted.clear();
    if (toolbar) toolbar.host.remove();
    toolbar = null;
    session = null;
    try {
      chrome.runtime.onMessage.removeListener(onMessage);
    } catch {}
    if (globalThis[KEY] === api) delete globalThis[KEY];
  }

  // For ink.js: the session, its marks, and the text marks that have a note (with where
  // they are), so notes can be shown on the page. Strokes saved or erased by ink.js are
  // added to or taken from the list here, so it stays the one list of the page's marks.
  function snapshot() {
    const noted = marks
      .filter((mark) => mark.kind === "text" && mark.note && ranges.has(mark.id))
      .map((mark) => ({ id: mark.id, note: mark.note, color: mark.color, range: ranges.get(mark.id) }));
    return { session, marks: marks.slice(), noted };
  }
  const adopt = (mark) => {
    if (!marks.some((item) => item.id === mark.id)) marks.push(mark);
  };
  const forget = (id) => {
    marks = marks.filter((item) => item.id !== id);
  };

  // What the side panel calls through chrome.scripting.executeScript, and ink.js directly.
  const api = {
    alive, state, reveal, teardown, snapshot, adopt, forget,
    text: { buildIndex, locate, rangeFor, offsetOf, normalize, isSpace },
  };
  globalThis[KEY] = api;
  reported = JSON.stringify(state()); // an idle page has nothing to report

  chrome.runtime.onMessage.addListener(onMessage);
  chrome.storage.local.get("markColor").then((stored) => {
    if (COLORS.includes(stored.markColor)) lastColor = stored.markColor;
  }).catch(() => {});
  load();
})();
