// A small Markdown renderer for the agent's answers. Everything is HTML-escaped first, so
// text from a web page or from the model can never become markup or script in the panel.
(function () {
  const escapeHtml = (s) =>
    s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  function inline(text) {
    const codes = [];
    let out = escapeHtml(text).replace(/`([^`]+)`/g, (_, code) => {
      codes.push(code);
      return `\u0000${codes.length - 1}\u0000`;
    });
    out = out
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/__([^_]+)__/g, "<strong>$1</strong>")
      .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\w)/g, "$1<em>$2</em>")
      .replace(/(^|[^_\w])_([^_\s][^_]*?)_(?!\w)/g, "$1<em>$2</em>");
    return out.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[Number(i)]}</code>`);
  }

  const isRule = (line) => /^\s*([-*_])(\s*\1){2,}\s*$/.test(line);
  const listItem = (line) => /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(line);
  const tableCells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  const isTableDivider = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);

  function renderList(lines, start) {
    // Consumes a run of list lines; deeper indentation becomes a nested list.
    const first = listItem(lines[start]);
    const indent = first[1].length;
    const tag = /\d/.test(first[2]) ? "ol" : "ul";
    let html = `<${tag}>`;
    let i = start;
    while (i < lines.length) {
      const item = listItem(lines[i]);
      if (!item || item[1].length < indent) break;
      if (item[1].length > indent) {
        const nested = renderList(lines, i);
        html = html.replace(/<\/li>$/, "") + nested.html + "</li>";
        i = nested.next;
        continue;
      }
      let body = item[3];
      i += 1;
      // Lines indented under an item, that are not items themselves, continue its text.
      while (i < lines.length && lines[i].trim() && !listItem(lines[i]) && /^\s+/.test(lines[i])) {
        body += " " + lines[i].trim();
        i += 1;
      }
      html += `<li>${inline(body)}</li>`;
    }
    return { html: html + `</${tag}>`, next: i };
  }

  function renderMarkdown(source) {
    const lines = String(source).replace(/\r\n?/g, "\n").split("\n");
    let html = "";
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }

      const fence = /^\s*```/.exec(line);
      if (fence) {
        const code = [];
        i += 1;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1;
        html += `<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`;
        continue;
      }
      const heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
      if (heading) {
        const level = Math.min(heading[1].length + 1, 5); // the panel's own title is h1
        html += `<h${level}>${inline(heading[2])}</h${level}>`;
        i += 1;
        continue;
      }
      if (isRule(line)) { html += "<hr>"; i += 1; continue; }
      if (/^\s*>/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) { quote.push(lines[i].replace(/^\s*>\s?/, "")); i += 1; }
        html += `<blockquote>${renderMarkdown(quote.join("\n"))}</blockquote>`;
        continue;
      }
      if (line.includes("|") && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
        const head = tableCells(line);
        i += 2;
        let rows = "";
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          rows += "<tr>" + tableCells(lines[i]).map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>";
          i += 1;
        }
        html += `<div class="table-wrap"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
        continue;
      }
      if (listItem(line)) {
        const list = renderList(lines, i);
        html += list.html;
        i = list.next;
        continue;
      }
      const paragraph = [];
      while (
        i < lines.length && lines[i].trim() && !/^\s*```/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i]) &&
        !/^\s*>/.test(lines[i]) && !listItem(lines[i]) && !isRule(lines[i])
      ) { paragraph.push(lines[i].trim()); i += 1; }
      html += `<p>${inline(paragraph.join(" "))}</p>`;
    }
    return html;
  }

  globalThis.renderMarkdown = renderMarkdown;
  if (typeof module !== "undefined") module.exports = { renderMarkdown };
})();
