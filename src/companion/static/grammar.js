// The grammar tab. Lessons come from /api/grammar (they ship with the app); each one is shown
// like a word card: cartoon, rule, tables, the keyword chain, a hidden story that is read
// aloud, examples and review buttons. Text is always inserted with textContent.
// The address keeps the place: #g/<section id>.
"use strict";
{
  const S = window.Slowka;
  const sound = window.SlowkaSound;
  const $ = (id) => document.getElementById(id);
  const DUE = "to-review"; // the extra entry in the section list
  const REMEMBER = "slowka.grammar.section";
  let data = null; // { language, today, sections }

  const isGrammar = () => location.hash.startsWith("#g");
  const wanted = () => {
    let fromAddress = "";
    try {
      fromAddress = decodeURIComponent(location.hash.slice(3));
    } catch {} // a damaged address: fall back to the remembered section
    return fromAddress || localStorage.getItem(REMEMBER) || "";
  };

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }

  const SPEAKER =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h4l5 4V5L8 9H4z" fill="currentColor"/><path d="M16 8.5a5 5 0 0 1 0 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';

  // What the cartoon player and the story reader (written for word cards) need to know.
  function asCard(lesson) {
    const first = lesson.examples[0];
    return {
      polish: first.pl,
      image_url: lesson.image_url,
      image_alt: lesson.image_alt,
      soundtrack: lesson.soundtrack,
      sound_parts: lesson.chain.map((link) => ({ part: link.part, keyword: link.keyword })),
      sound_alike_language: data.language,
      scene: lesson.story,
      story_language: data.language,
      example_pl: first.pl,
      example_translation: first.it,
      // The story's recorded voice: played when there is one, asked for when there is not.
      voice: { kind: "grammar", id: lesson.id },
      voice_url: lesson.voice_url || null,
      voice_clips: lesson.voice_clips || null, // where its keywords and first example are in it
    };
  }

  function table(t) {
    const head = el("tr", {}, ...t.headers.map((h) => el("th", { textContent: h, scope: "col" })));
    const rows = t.rows.map((row) =>
      el("tr", {}, ...row.map((cell, i) => el(i ? "td" : "th", i ? { textContent: cell, lang: "pl" } : { textContent: cell, scope: "row" }))),
    );
    const node = el("table", {}, el("caption", { textContent: t.caption }), el("thead", {}, head), el("tbody", {}, ...rows));
    return el("div", { className: "table-wrap" }, node);
  }

  function example(e) {
    const pl = el("span", { className: "pl", lang: "pl" });
    const at = e.highlight ? e.pl.indexOf(e.highlight) : -1;
    if (at >= 0) pl.append(e.pl.slice(0, at), el("mark", { textContent: e.highlight }), e.pl.slice(at + e.highlight.length));
    else pl.textContent = e.pl;
    const item = el("li");
    if (S.canSpeak) {
      const say = el("button", { className: "say", type: "button", title: "Hear it" });
      say.setAttribute("aria-label", `Hear: ${e.pl}`);
      say.innerHTML = SPEAKER; // a fixed icon, no data in it
      say.addEventListener("click", () => S.speak(e.pl));
      item.append(say);
    } else {
      item.append(el("span", { className: "gap" }));
    }
    item.append(pl, el("span", { className: "it", textContent: e.it }));
    return item;
  }

  function renderLesson(lesson) {
    const node = $("lesson-template").content.firstElementChild.cloneNode(true);
    node.dataset.lesson = lesson.id;
    const card = asCard(lesson);
    const artBox = node.querySelector(".art");
    if (lesson.image_url) {
      artBox.append(S.picture(card));
    } else {
      // Cartoons are drawn a few a day; this lesson's can be asked for now.
      artBox.classList.add("empty");
      const draw = el("button", { className: "draw", type: "button", textContent: DRAW_LABEL });
      draw.dataset.lesson = lesson.id;
      draw.addEventListener("click", () => startDrawing(lesson.id));
      artBox.append(draw);
    }
    node.querySelector(".title").textContent = lesson.title;
    node.querySelector(".level").textContent = lesson.level;
    node.querySelector(".summary").textContent = lesson.summary;
    node.querySelector(".explanation").textContent = lesson.explanation;
    node.querySelector(".tables").append(...(lesson.tables || []).map(table));
    node.querySelector(".alike").append(
      ...lesson.chain.map((link) =>
        el("span", { className: "chunk" }, el("span", { lang: "pl", textContent: link.part }), " ≈ ", el("b", { textContent: link.keyword }), " ", el("i", { textContent: link.stands_for })),
      ),
    );
    node.querySelector(".scene").textContent = lesson.story;
    S.storyToggle(node, card);
    node.querySelector(".examples").append(...lesson.examples.map(example));
    const pitfalls = node.querySelector(".pitfalls");
    if (lesson.pitfalls && lesson.pitfalls.length) pitfalls.append(...lesson.pitfalls.map((text) => el("li", { textContent: text })));
    else pitfalls.remove();
    S.markButtons(node.querySelector(".marks"), lesson, showProgress, (mark) =>
      S.api("/api/grammar/mark", { method: "POST", body: { lesson: lesson.id, mark } }),
    );
    return node;
  }

  // ---------- drawing a lesson's cartoon on request ----------
  const DRAW_LABEL = "🎬 Draw this lesson's cartoon (1–2 min)";
  let watching = false;

  function showDrawing(status) {
    for (const button of document.querySelectorAll("#g-lessons .draw")) {
      const mine = status.state === "running" && button.dataset.lesson === status.lesson;
      button.disabled = status.state === "running";
      button.textContent = mine ? "Drawing the cartoon…" : DRAW_LABEL;
    }
  }

  // The finished cartoon goes into its own card only: the other cards (an open story,
  // a voice reading) are left alone.
  async function showNewCartoon(lessonId) {
    data = await S.api("/api/grammar");
    const lesson = data.sections.flatMap((s) => s.lessons).find((l) => l.id === lessonId);
    const old = [...document.querySelectorAll("#g-lessons .lesson")].find((n) => n.dataset.lesson === lessonId);
    if (!lesson || !old) return;
    if (!old.querySelector(".story").hidden && sound) sound.stop(); // its story was being read
    old.replaceWith(renderLesson(lesson));
  }

  async function watchDrawing() {
    if (watching) return;
    watching = true;
    let misses = 0;
    try {
      for (;;) {
        let status;
        try {
          status = await S.api("/api/grammar/draw");
          misses = 0;
        } catch (error) {
          // The mini PC may be busy or restarting: try a few more times before giving up.
          misses += 1;
          if (misses >= 5) {
            showDrawing({ state: "idle" });
            S.notify(`${error.message} Reload the page to see whether the cartoon was drawn.`);
            return;
          }
        }
        if (status) {
          showDrawing(status);
          if (status.state !== "running") {
            if (status.state === "error") S.notify(status.message);
            if (status.state === "done") await showNewCartoon(status.lesson).catch((error) => S.notify(error.message));
            return;
          }
        }
        await new Promise((resolve) => setTimeout(resolve, 3000));
      }
    } finally {
      watching = false;
    }
  }

  async function startDrawing(lessonId) {
    S.notify("");
    try {
      showDrawing(await S.api("/api/grammar/draw", { method: "POST", body: { lesson: lessonId } }));
      watchDrawing();
    } catch (error) {
      S.notify(error.message);
    }
  }

  const isDue = (lesson) => Boolean(lesson.due_on) && lesson.due_on <= data.today;
  const dueLessons = () => data.sections.flatMap((s) => s.lessons).filter(isDue);

  function current() {
    const id = wanted();
    if (id === DUE) return { id: DUE, title: "To review", intro: "The lessons whose review day has come.", lessons: dueLessons() };
    return data.sections.find((s) => s.id === id) || data.sections[0];
  }

  function showProgress() {
    const all = data.sections.flatMap((s) => s.lessons);
    const studied = all.filter((l) => l.last_mark).length;
    const knew = all.filter((l) => l.last_mark === "knew").length;
    $("g-progress").textContent = `${all.length} lessons · ${studied} studied · ${knew} known · ${dueLessons().length} to review`;
    for (const option of $("g-section").options) {
      const section = data.sections.find((s) => s.id === option.value);
      if (section) option.textContent = `${section.title} (${section.lessons.filter((l) => l.last_mark).length}/${section.lessons.length})`;
      else option.textContent = `★ To review (${dueLessons().length})`;
    }
  }

  function showSection() {
    const select = $("g-section");
    if (!select.options.length) {
      select.append(el("option", { value: DUE }), ...data.sections.map((s) => el("option", { value: s.id })));
    }
    const section = current();
    if (!section) {
      $("g-lessons").replaceChildren();
      $("g-empty").hidden = false;
      return;
    }
    if (section.id !== DUE) localStorage.setItem(REMEMBER, section.id);
    // Give a bare #g its section in the address without a new history step, so the Back
    // button leaves the grammar tab instead of showing the same section again.
    const address = `#g/${encodeURIComponent(section.id)}`;
    if (location.hash !== address) history.replaceState(null, "", address);
    select.value = section.id;
    const index = select.selectedIndex;
    $("g-prev").disabled = index <= 0;
    $("g-next").disabled = index >= select.options.length - 1;
    $("g-intro").textContent = section.intro;
    $("g-lessons").replaceChildren(...section.lessons.map(renderLesson));
    $("g-empty").hidden = section.lessons.length > 0;
    showProgress();
    window.scrollTo(0, 0);
  }

  async function route() {
    const grammar = isGrammar();
    $("words-view").hidden = grammar;
    $("grammar-view").hidden = !grammar;
    document.querySelector(".days").hidden = grammar;
    $("tab-words").setAttribute("aria-pressed", String(!grammar));
    $("tab-grammar").setAttribute("aria-pressed", String(grammar));
    if (sound) sound.stop();
    if (!grammar) return;
    try {
      if (!data) data = await S.api("/api/grammar");
    } catch (error) {
      S.notify(error.message);
      return;
    }
    showSection();
    // A cartoon may still be on its way from before the page was reloaded.
    S.api("/api/grammar/draw").then((status) => { if (status.state === "running") { showDrawing(status); watchDrawing(); } }).catch(() => {});
  }

  const go = (id) => { location.hash = `g/${encodeURIComponent(id)}`; };
  $("tab-grammar").addEventListener("click", () => { location.hash = "g"; });
  $("tab-words").addEventListener("click", () => { location.hash = ""; });
  $("g-section").addEventListener("change", () => go($("g-section").value));
  const step = (by) => {
    const select = $("g-section");
    const option = select.options[select.selectedIndex + by];
    if (option) go(option.value);
  };
  $("g-prev").addEventListener("click", () => step(-1));
  $("g-next").addEventListener("click", () => step(1));
  window.addEventListener("hashchange", route);
  route();
}
