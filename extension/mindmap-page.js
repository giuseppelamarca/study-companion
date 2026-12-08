// Full-size mind map in its own tab: drag to move, scroll or +/- to zoom, click a node to
// read it in full. The address is mindmap.html#<session id>/marks for the map made from
// the marks, or mindmap.html#<session id>/<message id> for an older one from the
// conversation.
{
  const $ = (id) => document.getElementById(id);
  let svg = null;
  let view = null; // current viewBox {x, y, w, h}
  let full = null; // the whole map's viewBox

  const setView = (v) => {
    view = v;
    svg.setAttribute("viewBox", `${v.x} ${v.y} ${v.w} ${v.h}`);
  };

  function fit() {
    const stage = $("stage").getBoundingClientRect();
    const ratio = stage.width / Math.max(stage.height, 1);
    let { w, h } = full;
    if (w / h > ratio) h = w / ratio;
    else w = h * ratio;
    setView({ x: full.x - (w - full.w) / 2, y: full.y - (h - full.h) / 2, w, h });
  }

  function zoom(factor, cx = 0.5, cy = 0.5) {
    const w = Math.min(Math.max(view.w * factor, full.w / 8), full.w * 4);
    const h = (w / view.w) * view.h;
    setView({ x: view.x + (view.w - w) * cx, y: view.y + (view.h - h) * cy, w, h });
  }

  function enablePanZoom() {
    const stage = $("stage");
    stage.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = stage.getBoundingClientRect();
      zoom(e.deltaY > 0 ? 1.12 : 1 / 1.12, (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
    }, { passive: false });
    let drag = null;
    stage.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".mm-node")) return;
      drag = { x: e.clientX, y: e.clientY, view };
      stage.setPointerCapture(e.pointerId);
      stage.classList.add("dragging");
    });
    stage.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const r = stage.getBoundingClientRect();
      const scale = drag.view.w / r.width;
      setView({ ...drag.view, x: drag.view.x - (e.clientX - drag.x) * scale, y: drag.view.y - (e.clientY - drag.y) * scale });
    });
    const end = () => { drag = null; stage.classList.remove("dragging"); };
    stage.addEventListener("pointerup", end);
    stage.addEventListener("pointercancel", end);
    stage.addEventListener("keydown", (e) => {
      const step = view.w * 0.08;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
      if (moves[e.key]) { e.preventDefault(); setView({ ...view, x: view.x + moves[e.key][0], y: view.y + moves[e.key][1] }); }
      if (e.key === "+" || e.key === "=") zoom(1 / 1.2);
      if (e.key === "-") zoom(1.2);
      if (e.key === "0") fit();
    });
    $("zoom-in").addEventListener("click", () => zoom(1 / 1.2));
    $("zoom-out").addEventListener("click", () => zoom(1.2));
    $("fit").addEventListener("click", fit);
    window.addEventListener("resize", fit);
  }

  function download(title) {
    const copy = svg.cloneNode(true);
    copy.setAttribute("viewBox", `${full.x} ${full.y} ${full.w} ${full.h}`);
    copy.setAttribute("width", Math.ceil(full.w));
    copy.setAttribute("height", Math.ceil(full.h));
    const blob = new Blob([new XMLSerializer().serializeToString(copy)], { type: "image/svg+xml" });
    const link = Object.assign(document.createElement("a"), {
      href: URL.createObjectURL(blob),
      download: `${title.replace(/[^\p{L}\p{N} _-]+/gu, "").trim().slice(0, 60) || "mind-map"}.svg`,
    });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  // ---------- the map made from the marks: mindmap.html#<session id>/marks ----------
  // Read again while its keywords are being written, and when this tab comes back to the
  // front (marks may have been made or deleted meanwhile).

  const POLL_MS = 2000;
  let config = null;
  let sessionId = "";
  let shownJson = "";
  let pollTimer = null;
  let panZoom = false;

  async function get(path) {
    const response = await fetch(`${config.server.replace(/\/+$/, "")}${path}`, {
      headers: { "X-Companion": "1", ...(config.token ? { Authorization: `Bearer ${config.token}` } : {}) },
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `The mini PC answered ${response.status}.`);
    return data;
  }

  function show(data, title) {
    const fresh = !svg;
    const old = svg;
    svg = MindMap.render(data, { onSelect: select });
    if (old) old.replaceWith(svg);
    else $("stage").append(svg);
    const [x, y, w, h] = svg.getAttribute("viewBox").split(" ").map(Number);
    full = { x, y, w, h };
    if (fresh || !view) fit();
    else setView(view); // keep where you were
    if (!panZoom) {
      panZoom = true;
      enablePanZoom();
      $("download").addEventListener("click", () => download(title()));
    }
  }

  function hideNote() {
    $("note").hidden = true;
  }

  // A node reached with Tab off the part shown: bring it into view.
  function keepInView() {
    const g = document.activeElement;
    if (!svg || !g || !svg.contains(g) || !view) return;
    const box = g.getBBox();
    if (box.x >= view.x && box.y >= view.y && box.x + box.width <= view.x + view.w && box.y + box.height <= view.y + view.h) return;
    setView({ ...view, x: box.x + box.width / 2 - view.w / 2, y: box.y + box.height / 2 - view.h / 2 });
  }

  // A node clicked, reached with Tab, or Enter: what it stands for, in full.
  function select(node, color) {
    keepInView();
    const fromMarks = node.hover !== undefined; // else a node of an older map, with its note
    $("note").style.setProperty("--note-color", node.swatch || color);
    $("note-label").textContent = node.label;
    $("note-text").textContent = fromMarks ? "" : node.note || "";
    $("note-quote").textContent = !fromMarks ? "" : node.markId != null ? node.quote : node.heading || node.hover;
    $("note-quote").hidden = !$("note-quote").textContent;
    $("note-more").textContent = node.note ? `Note: ${node.note}` : "";
    $("note-more").hidden = !node.note;
    $("note-hint").hidden = true;
    $("note-show").hidden = node.markId == null;
    $("note-show").onclick = () => reveal(node.markId);
    $("note").hidden = false;
  }

  // The side panel, open on this session, goes to the passage on the page or the copy.
  async function reveal(markId) {
    const reply = await chrome.runtime.sendMessage({ type: "mindmap:reveal", sessionId, markId }).catch(() => null);
    $("note-hint").textContent = reply && reply.ok ? "" : "Open the Study Companion panel on this session to go to the passage.";
    $("note-hint").hidden = Boolean(reply && reply.ok);
  }

  async function loadMarksMap() {
    clearTimeout(pollTimer);
    let map;
    try {
      map = await get(`/api/study/sessions/${encodeURIComponent(sessionId)}/map`);
    } catch (error) {
      $("error").textContent = error.message;
      $("error").hidden = false;
      return;
    }
    $("error").hidden = true;
    const status = map.status === "building" ? "Writing keywords…" : map.error || "";
    $("status").textContent = status;
    $("status").hidden = !status;
    if (map.status === "building") pollTimer = setTimeout(loadMarksMap, POLL_MS);
    const json = JSON.stringify(map.branches) + map.central;
    if (json === shownJson) return;
    shownJson = json;
    document.title = `Mind map: ${map.central}`;
    $("title").textContent = map.central;
    if (!map.branches.length) hideNote();
    show(MindMap.fromMarks(map), () => map.central);
  }

  // ---------- an older map, drawn by the model from the conversation ----------

  async function loadMessageMap(messageId) {
    const session = await get(`/api/study/sessions/${encodeURIComponent(sessionId)}`);
    const maps = session.messages.filter((m) => m.role === "assistant" && m.kind === "mindmap");
    const message = maps.find((m) => String(m.id) === messageId) || maps[maps.length - 1];
    if (!message) throw new Error("This session has no mind map yet.");
    const data = JSON.parse(message.content);
    document.title = `Mind map: ${data.central}`;
    $("title").textContent = `${data.central} · ${session.title}`;
    show(data, () => data.central);
  }

  (async function start() {
    const [id, messageId] = location.hash.slice(1).split("/");
    sessionId = id || "";
    try {
      ({ config } = await chrome.storage.local.get("config"));
      if (!config || !config.server) throw new Error("Set the mini PC's address in the side panel first.");
      if (messageId === "marks") {
        await loadMarksMap();
        const again = () => { if (!document.hidden) loadMarksMap(); };
        document.addEventListener("visibilitychange", again);
        addEventListener("focus", again);
      } else {
        await loadMessageMap(messageId);
      }
      $("stage").focus();
    } catch (error) {
      $("error").textContent = error.message;
      $("error").hidden = false;
    }
  })();
}
