// Full-size mind map in its own tab: drag to move, scroll or +/- to zoom, click a node to
// read its note. The address is mindmap.html#<session id>/<message id>.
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

  (async function start() {
    const [sessionId, messageId] = location.hash.slice(1).split("/");
    try {
      const { config } = await chrome.storage.local.get("config");
      if (!config || !config.server) throw new Error("Set the mini PC's address in the side panel first.");
      const response = await fetch(`${config.server.replace(/\/+$/, "")}/api/study/sessions/${encodeURIComponent(sessionId)}`, {
        headers: config.token ? { Authorization: `Bearer ${config.token}` } : {},
      });
      if (!response.ok) throw new Error(`The mini PC answered ${response.status}.`);
      const session = await response.json();
      const maps = session.messages.filter((m) => m.role === "assistant" && m.kind === "mindmap");
      const message = maps.find((m) => String(m.id) === messageId) || maps[maps.length - 1];
      if (!message) throw new Error("This session has no mind map yet.");
      const data = JSON.parse(message.content);
      document.title = `Mind map: ${data.central}`;
      $("title").textContent = `${data.central} · ${session.title}`;
      svg = MindMap.render(data, {
        onSelect(node, color) {
          $("note-label").textContent = node.label;
          $("note-text").textContent = node.note || "";
          $("note").style.setProperty("--note-color", color);
          $("note").hidden = false;
        },
      });
      $("stage").append(svg);
      const [x, y, w, h] = svg.getAttribute("viewBox").split(" ").map(Number);
      full = { x, y, w, h };
      fit();
      enablePanZoom();
      $("download").addEventListener("click", () => download(data.central));
      $("stage").focus();
    } catch (error) {
      $("error").textContent = error.message;
      $("error").hidden = false;
    }
  })();
}
