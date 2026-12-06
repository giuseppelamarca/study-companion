// Draws a mind map (the JSON the server stores) as an SVG element: the central topic in
// the middle, main branches split between the right and the left, each branch in its own
// colour. Built with DOM calls only: every label goes in with textContent, and the branch
// icons (already cleaned on the server) are shown as images, where nothing can run.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const COLORS = ["#e4572e", "#2a9d8f", "#3a86ff", "#e83f6f", "#9b5de5", "#f2a541", "#43aa8b", "#6c757d"];
  const FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
  const STYLE = {
    1: { size: 15, weight: 700, padX: 14, height: 34 },
    2: { size: 13.5, weight: 600, padX: 10, height: 28 },
    3: { size: 12.5, weight: 450, padX: 4, height: 22 },
  };
  const ROW = 32;         // vertical space per leaf
  const BRANCH_GAP = 18;  // extra space between main branches
  const COL_GAP = 46;     // horizontal space between levels
  const ICON = 20;

  const canvas = document.createElement("canvas").getContext("2d");
  function textWidth(text, depth) {
    const s = STYLE[depth] || STYLE[3];
    canvas.font = `${s.weight} ${s.size}px ${FONT}`;
    return canvas.measureText(text).width;
  }

  function el(name, attrs = {}, parent) {
    const node = document.createElementNS(NS, name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (parent) parent.append(node);
    return node;
  }

  function leaves(node) {
    return node.children && node.children.length ? node.children.reduce((sum, c) => sum + leaves(c), 0) : 1;
  }

  // Width of the box drawn for a node.
  function boxWidth(node, depth) {
    const s = STYLE[depth] || STYLE[3];
    return textWidth(node.label, depth) + s.padX * 2 + (depth === 1 && node.icon ? ICON + 6 : 0);
  }

  // Split the main branches into a right and a left side with about the same height.
  function split(branches) {
    const total = branches.reduce((sum, b) => sum + leaves(b), 0);
    const right = [];
    let used = 0;
    for (const branch of branches) {
      if (right.length && used + leaves(branch) / 2 > total / 2) break;
      right.push(branch);
      used += leaves(branch);
    }
    return { right, left: branches.slice(right.length) };
  }

  // Lay out one side. Returns nodes with x (distance from the centre's edge), y, depth.
  function layoutSide(branches, colorIndex) {
    const placed = [];
    const colWidth = { 1: 0, 2: 0, 3: 0 };
    const walk = (node, depth) => {
      colWidth[depth] = Math.max(colWidth[depth], boxWidth(node, depth));
      (node.children || []).forEach((c) => walk(c, depth + 1));
    };
    branches.forEach((b) => walk(b, 1));
    const colX = { 1: 0, 2: colWidth[1] + COL_GAP, 3: colWidth[1] + COL_GAP + colWidth[2] + COL_GAP };

    let y = 0;
    const place = (node, depth, color, parent) => {
      const item = { node, depth, color, parent, x: colX[depth], w: boxWidth(node, depth) };
      placed.push(item);
      const kids = node.children || [];
      if (!kids.length) {
        item.y = y + ROW / 2;
        y += ROW;
      } else {
        const ys = kids.map((child) => place(child, depth + 1, color, item).y);
        item.y = (ys[0] + ys[ys.length - 1]) / 2;
      }
      return item;
    };
    branches.forEach((branch, i) => {
      place(branch, 1, COLORS[(colorIndex + i) % COLORS.length], null);
      y += BRANCH_GAP;
    });
    const height = Math.max(0, y - BRANCH_GAP);
    const width = colX[3] + (colWidth[3] || 0);
    placed.forEach((p) => (p.y -= height / 2)); // centre the side vertically on the topic
    return { placed, height, width };
  }

  function render(data, { onSelect } = {}) {
    const { right, left } = split(data.branches || []);
    const R = layoutSide(right, 0);
    const L = layoutSide(left, right.length);
    const centralW = Math.max(120, textWidth(data.central, 1) * 1.25 + 40);
    const centralH = 54;
    const gap = 60;
    const half = centralW / 2 + gap;
    const height = Math.max(R.height, L.height, centralH) + 40;
    const width = half * 2 + R.width + L.width + 40;
    const cx = 20 + L.width + half;
    const cy = height / 2;

    const svg = el("svg", { xmlns: NS, viewBox: `0 0 ${Math.ceil(width)} ${Math.ceil(height)}`, role: "img", class: "mindmap" });
    el("title", {}, svg).textContent = `Mind map: ${data.central}`;
    const style = el("style", {}, svg);
    style.textContent = `
      .mindmap { font-family: ${FONT}; }
      .mm-bg { fill: #ffffff; }
      .mm-central rect { fill: #26303b; }
      .mm-central text { fill: #ffffff; font-weight: 750; }
      .mm-d1 text { fill: #ffffff; font-weight: 700; }
      .mm-d2 text { fill: #1f2328; font-weight: 600; }
      .mm-d3 text { fill: #3b4148; }
      .mm-node { cursor: pointer; }
      .mm-node:hover rect, .mm-node.selected rect { filter: brightness(1.08); }
      .mm-node.selected text { text-decoration: underline; }
      @media (prefers-color-scheme: dark) {
        .mm-bg { fill: #16181b; }
        .mm-central rect { fill: #eceae6; }
        .mm-central text { fill: #16181b; }
        .mm-d2 text { fill: #eceae6; }
        .mm-d3 text { fill: #c9ccd1; }
      }`;
    el("rect", { class: "mm-bg", x: 0, y: 0, width: Math.ceil(width), height: Math.ceil(height) }, svg);
    const links = el("g", { fill: "none", "stroke-linecap": "round" }, svg);
    const nodes = el("g", {}, svg);

    const draw = (side, dir) => {
      const anchorX = (item) => (dir > 0 ? cx + half + item.x : cx - half - item.x);
      for (const item of side.placed) {
        const s = STYLE[item.depth] || STYLE[3];
        const x0 = anchorX(item);              // edge nearest the centre
        const left = dir > 0 ? x0 : x0 - item.w; // left edge of the box
        const y = cy + item.y;

        // link from the parent (or the centre) to this node
        const px = item.parent ? anchorX(item.parent) + dir * item.parent.w : cx + dir * (centralW / 2);
        const py = item.parent ? cy + item.parent.y : cy;
        const mid = (px + x0) / 2;
        el("path", {
          d: `M ${px} ${py} C ${mid} ${py}, ${mid} ${y}, ${x0} ${y}`,
          stroke: item.color,
          "stroke-width": item.depth === 1 ? 5 : item.depth === 2 ? 3 : 1.8,
          opacity: item.depth === 3 ? 0.7 : 1,
        }, links);

        const g = el("g", { class: `mm-node mm-d${item.depth}`, tabindex: 0 }, nodes);
        if (item.depth === 1) {
          el("rect", { x: left, y: y - s.height / 2, width: item.w, height: s.height, rx: s.height / 2, fill: item.color }, g);
        } else if (item.depth === 2) {
          el("rect", { x: left, y: y - s.height / 2, width: item.w, height: s.height, rx: 9, fill: item.color, "fill-opacity": 0.16, stroke: item.color, "stroke-width": 1.5 }, g);
        } else {
          el("rect", { x: left, y: y - s.height / 2, width: item.w, height: s.height, fill: "transparent" }, g);
        }
        let textX = left + s.padX;
        if (item.depth === 1 && item.node.icon) {
          el("image", {
            href: "data:image/svg+xml;charset=utf-8," + encodeURIComponent(item.node.icon),
            x: textX, y: y - ICON / 2, width: ICON, height: ICON,
          }, g);
          textX += ICON + 6;
        }
        const text = el("text", { x: textX, y, "dominant-baseline": "central", "font-size": s.size }, g);
        text.textContent = item.node.label;
        if (item.node.note) el("title", {}, g).textContent = item.node.note;
        const select = () => {
          svg.querySelectorAll(".mm-node.selected").forEach((n) => n.classList.remove("selected"));
          g.classList.add("selected");
          if (onSelect) onSelect(item.node, item.color);
        };
        g.addEventListener("click", select);
        g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); } });
      }
    };
    draw(R, 1);
    draw(L, -1);

    const central = el("g", { class: "mm-central mm-node", tabindex: 0 }, nodes);
    el("rect", { x: cx - centralW / 2, y: cy - centralH / 2, width: centralW, height: centralH, rx: 16 }, central);
    const ct = el("text", { x: cx, y: cy, "text-anchor": "middle", "dominant-baseline": "central", "font-size": 18 }, central);
    ct.textContent = data.central;
    return svg;
  }

  // An outline of the same tree, for the narrow side panel.
  function outline(data) {
    const list = document.createElement("ol");
    list.className = "mm-outline";
    (data.branches || []).forEach((branch, i) => {
      const color = COLORS[i % COLORS.length];
      const add = (node, parent, depth) => {
        const item = document.createElement("li");
        item.style.setProperty("--mm-color", color);
        item.className = `mm-o${depth}`;
        const label = document.createElement("strong");
        label.textContent = node.label;
        item.append(label);
        if (node.note) {
          const note = document.createElement("span");
          note.textContent = ` ${node.note}`;
          item.append(note);
        }
        if (node.children && node.children.length) {
          const sub = document.createElement("ul");
          node.children.forEach((child) => add(child, sub, depth + 1));
          item.append(sub);
        }
        parent.append(item);
      };
      add(branch, list, 1);
    });
    return list;
  }

  globalThis.MindMap = { render, outline, COLORS };
})();
