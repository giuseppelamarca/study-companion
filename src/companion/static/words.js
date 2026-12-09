// The words page. Everything comes from the mini PC's /api/polish routes; text is always
// inserted with textContent, and pictures are shown through <img>, never inlined.
{
  const $ = (id) => document.getElementById(id);
  const POLL_MS = 2000;
  const MARK_LABEL = { knew: "Knew it", shaky: "Shaky", forgot: "Forgot" };
  let today = "";
  let current = "";      // the day on screen, YYYY-MM-DD
  let jobRunning = false;

  async function api(path, options = {}) {
    const init = { ...options, headers: { ...(options.headers || {}) } };
    if (init.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(init.body);
    }
    if (init.method && init.method !== "GET") init.headers["X-Companion"] = "1";
    let response;
    try {
      response = await fetch(path, init);
    } catch {
      throw new Error("Cannot reach the mini PC.");
    }
    if (response.status === 401) {
      location.href = "/login";
      throw new Error("Signed out.");
    }
    const data = response.status === 204 ? null : await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data && typeof data.detail === "string" ? data.detail : `Error ${response.status}`);
    return data;
  }

  function notify(text) {
    $("notice").textContent = text;
    $("notice").hidden = !text;
  }

  function dayLabel(iso) {
    if (iso === today) return "Today";
    const d = new Date(iso + "T12:00:00");
    const diff = Math.round((new Date(today + "T12:00:00") - d) / 86400000);
    if (diff === 1) return "Yesterday";
    return d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  }

  // ---------- pronunciation (the phone's own Polish voice, free) ----------
  const canSpeak = "speechSynthesis" in window;
  function speak(word) {
    const u = new SpeechSynthesisUtterance(word);
    u.lang = "pl-PL";
    u.rate = 0.85;
    const voice = speechSynthesis.getVoices().find((v) => v.lang && v.lang.toLowerCase().startsWith("pl"));
    if (voice) u.voice = voice;
    // A story being read stops, as it always did: a recorded one too, which cancel() misses.
    if (sound) sound.stopStory();
    speechSynthesis.cancel();
    speechSynthesis.speak(u);
  }

  // The word's button: the Polish word as the recorded voice says it, when the card's
  // recording has it, else the device voice.
  function sayWord(card) {
    if (!sound || !card.voice_url || !card.voice_clips || !sound.enabled() || !sound.unlock()) {
      if (canSpeak) speak(card.polish);
      return;
    }
    sound.stopStory();
    if (canSpeak) speechSynthesis.cancel();
    sound.sayWord(card).catch(() => false).then((played) => { if (!played && canSpeak) speak(card.polish); });
  }

  // ---------- cards ----------
  // Each picture is a cartoon of a few seconds that plays once. It starts silently when its
  // card scrolls into view, and a tap plays it again with its soundtrack (sound.js). A new
  // URL (?play=N) gives the browser a fresh copy of the SVG, which restarts its animation;
  // the sound starts when that copy has loaded, so picture and sound share one clock.
  const sound = window.SlowkaSound;
  let plays = 0;
  let soundTaps = 0;
  const waiting = new Map(); // cartoon waiting for its recording before it starts -> its latest tap
  function playCartoon(img, withSoundFor = null) {
    plays += 1;
    img.onload = withSoundFor ? () => sound.play(withSoundFor.soundtrack, withSoundFor) : null;
    img.src = `${img.dataset.src}${img.dataset.src.includes("?") ? "&" : "?"}play=${plays}`;
  }
  const cartoonObserver =
    "IntersectionObserver" in window
      ? new IntersectionObserver(
          (entries) =>
            entries.forEach((entry) => {
              if (!entry.isIntersecting) return;
              cartoonObserver.unobserve(entry.target);
              playCartoon(entry.target);
            }),
          { threshold: 0.6 },
        )
      : null;

  function picture(card, small = false) {
    if (card.image_url) {
      const img = document.createElement("img");
      img.alt = card.image_alt || `Picture for ${card.polish}`;
      img.decoding = "async";
      if (small) {
        img.src = card.image_url;
        img.loading = "lazy";
        img.width = 96;
        return img;
      }
      img.dataset.src = card.image_url;
      if (cartoonObserver) cartoonObserver.observe(img);
      else playCartoon(img);
      const button = document.createElement("button");
      button.type = "button";
      const hasSound = Boolean(card.soundtrack && sound);
      button.className = hasSound ? "replay has-sound" : "replay";
      button.title = hasSound ? "Play with sound" : "Play again";
      button.setAttribute("aria-label", `Play the cartoon for ${card.polish}${hasSound ? " with sound" : " again"}`);
      button.append(img);
      button.addEventListener("click", () => {
        // unlock() must run inside the tap; it says no when sound is switched off.
        if (!(hasSound && sound.unlock())) return playCartoon(img, null);
        // The recorded keywords must be decoded before the cartoon starts, so picture and
        // sound keep one clock: a short wait (at most 1.5 s, then the device voice).
        // Tapped again during the wait: still one cartoon, but this one is now the latest
        // tap, so it starts even if another cartoon was tapped in between.
        const again = waiting.has(img);
        waiting.set(img, ++soundTaps);
        if (again) return;
        sound.prepare(card).catch(() => false).then(() => {
          const tap = waiting.get(img);
          waiting.delete(img);
          if (tap === soundTaps) playCartoon(img, card); // else another cartoon was tapped meanwhile
        });
      });
      return button;
    }
    const box = document.createElement("div");
    box.className = "waiting";
    if (jobRunning && card.added_on === today) {
      box.append(Object.assign(document.createElement("span"), { className: "spinner" }), "Drawing the picture…");
    } else {
      box.textContent = "No picture yet";
    }
    return box;
  }

  // `send` posts the mark; the grammar tab passes its own (grammar.js).
  function markButtons(container, card, after, send = (mark) => api("/api/polish/mark", { method: "POST", body: { word: card.polish, mark } })) {
    const buttons = container.querySelectorAll("[data-mark]");
    const note = document.createElement("p");
    note.className = "next";
    const show = (mark, due) => {
      buttons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mark === mark)));
      note.textContent = mark && due ? `${MARK_LABEL[mark]} · next review ${dayLabel(due) === "Today" ? "today" : new Date(due + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : "";
    };
    show(card.last_mark, card.due_on);
    buttons.forEach((button) =>
      button.addEventListener("click", async () => {
        buttons.forEach((b) => (b.disabled = true));
        try {
          const result = await send(button.dataset.mark);
          card.last_mark = result.mark;
          card.due_on = result.next_review;
          show(result.mark, result.next_review);
          if (after) after();
        } catch (error) {
          notify(error.message);
        } finally {
          buttons.forEach((b) => (b.disabled = false));
        }
      }),
    );
    container.append(note);
  }

  function renderCard(card) {
    const node = $("card-template").content.firstElementChild.cloneNode(true);
    node.querySelector(".art").append(picture(card));
    node.querySelector(".word").textContent = card.polish;
    const speakButton = node.querySelector(".speak");
    // Without a device voice, only a recorded Polish clip can be played.
    if (canSpeak || (sound && card.voice_url && card.voice_clips)) speakButton.addEventListener("click", () => sayWord(card));
    else speakButton.remove();
    node.querySelector(".pos").textContent = card.part_of_speech || "";
    node.querySelector(".translation").textContent = card.translation || "";
    if (card.sound_parts && card.sound_parts.length) {
      // The keyword chain: each Polish chunk with the keyword that sounds like it.
      const chain = node.querySelector(".alike");
      card.sound_parts.forEach((p, i) => {
        if (i) chain.append(" · ");
        const piece = document.createElement("span");
        piece.className = "chunk";
        piece.append(Object.assign(document.createElement("span"), { lang: "pl", textContent: p.part }));
        piece.append(" ≈ ", Object.assign(document.createElement("b"), { textContent: p.keyword }));
        chain.append(piece);
      });
      node.querySelector(".lang").textContent = card.sound_alike_language ? `(${card.sound_alike_language})` : "";
    } else if (card.sound_alike) {
      node.querySelector(".alike").textContent = card.sound_alike;
      node.querySelector(".lang").textContent = card.sound_alike_language ? `(${card.sound_alike_language})` : "";
    } else {
      node.querySelector(".sounds").remove();
    }
    node.querySelector(".scene").textContent = card.scene || "";
    node.querySelector(".example .pl").textContent = card.example_pl || "";
    node.querySelector(".example .en").textContent = card.example_translation || "";
    storyToggle(node, card);
    markButtons(node.querySelector(".marks"), card);
    return node;
  }

  // The story and the example start hidden, so you can first try to remember them. The
  // button in the "Sounds like" box shows them and reads them aloud (sound on), or hides
  // them and stops the voice. The first time a story is read its recorded voice may still be
  // in the making: a line in the story box says so (sound.js).
  function storyToggle(node, card) {
    const story = node.querySelector(".story");
    const button = node.querySelector(".story-toggle");
    const status = story.querySelector(".voice-status");
    const voiceUi = { status: (text) => { if (status) status.textContent = text; }, notify };
    if (!button) {
      story.hidden = false; // no "Sounds like" box to hold the button
      return;
    }
    button.addEventListener("click", () => {
      const open = story.hidden;
      story.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
      const label = open ? "Hide the story" : "Show the story";
      button.setAttribute("aria-label", label);
      button.title = label;
      story.classList.remove("reading");
      if (!sound) return;
      if (open && sound.unlock()) {
        story.classList.add("reading");
        sound.readStory(card, () => story.classList.remove("reading"), voiceUi);
      } else {
        sound.stop();
      }
    });
  }

  async function showDay(iso) {
    notify("");
    let data;
    try {
      data = await api(`/api/polish/day/${iso}`);
    } catch (error) {
      notify(error.message);
      return;
    }
    today = data.today;
    current = data.day;
    $("day-title").textContent = dayLabel(current);
    $("prev").disabled = !data.previous;
    $("prev").dataset.day = data.previous || "";
    // You can always step forward to today, even if no day with words lies between.
    const next = data.next || (current < today ? today : "");
    $("next").disabled = !next;
    $("next").dataset.day = next;
    $("today").hidden = current === today;
    $("cards").replaceChildren(...data.cards.map(renderCard));
    $("empty").hidden = data.cards.length > 0;
    $("get-words").hidden = current !== today;
    $("empty-text").textContent = current === today ? "No words for today yet." : "No words on this day.";
    await showReview();
  }

  async function showReview() {
    if (current !== today) {
      $("review").hidden = true;
      return;
    }
    let due = [];
    try {
      due = await api("/api/polish/review");
    } catch {
      return;
    }
    $("review").hidden = due.length === 0;
    $("review-count").textContent = due.length ? `(${due.length})` : "";
    $("review-list").replaceChildren(
      ...due.map((card) => {
        const item = document.createElement("li");
        const front = document.createElement("div");
        front.className = "front";
        const word = Object.assign(document.createElement("strong"), { textContent: card.polish, lang: "pl" });
        const reveal = Object.assign(document.createElement("button"), { className: "reveal", textContent: "Check", type: "button" });
        front.append(word, reveal);
        const back = document.createElement("div");
        back.className = "back";
        back.hidden = true;
        const text = document.createElement("p");
        text.append(Object.assign(document.createElement("strong"), { textContent: card.translation }));
        if (card.sound_alike) text.append(document.createElement("br"), `Sounds like ${card.sound_alike}`);
        back.append(picture(card, true), text);
        const marks = document.createElement("div");
        marks.className = "marks";
        marks.hidden = true;
        for (const mark of ["knew", "shaky", "forgot"]) {
          marks.append(Object.assign(document.createElement("button"), { textContent: MARK_LABEL[mark], type: "button" }));
          marks.lastElementChild.dataset.mark = mark;
        }
        card.last_mark = null; // asked again today: start unmarked
        markButtons(marks, card, () => setTimeout(() => item.remove(), 600));
        reveal.addEventListener("click", () => {
          back.hidden = false;
          marks.hidden = false;
          reveal.hidden = true;
          if (canSpeak) speak(card.polish);
        });
        item.append(front, back, marks);
        return item;
      }),
    );
  }

  // ---------- settings and new words ----------
  async function loadSettings() {
    try {
      const s = await api("/api/polish/settings");
      $("per-day").min = s.min;
      $("per-day").max = s.max;
      $("per-day").value = s.words_per_day;
      $("per-day-value").textContent = s.words_per_day;
      const levels = new Map(s.levels.map((l) => [l.code, l.description]));
      $("level").replaceChildren(
        ...s.levels.map((l) => Object.assign(document.createElement("option"), { value: l.code, textContent: l.code })),
      );
      $("level").value = s.level;
      const help = () => ($("level-help").textContent = `${levels.get($("level").value)}. Applies to new words.`);
      help();
      $("level").onchange = async () => {
        help();
        try {
          await api("/api/polish/settings", { method: "PUT", body: { level: $("level").value } });
        } catch (error) {
          notify(error.message);
        }
      };
    } catch (error) {
      notify(error.message);
    }
    try {
      const h = await api("/api/health");
      $("spend").textContent = `Spent on the API today: $${h.spent_today_usd.toFixed(2)} of $${h.daily_budget_usd.toFixed(2)}`;
      if (!h.token_required) $("signout").hidden = true;
    } catch {
      /* not essential */
    }
  }

  $("per-day").addEventListener("input", () => ($("per-day-value").textContent = $("per-day").value));
  $("per-day").addEventListener("change", async () => {
    try {
      await api("/api/polish/settings", { method: "PUT", body: { words_per_day: Number($("per-day").value) } });
    } catch (error) {
      notify(error.message);
    }
  });

  function showJob(status) {
    jobRunning = status.state === "running";
    const line = $("job");
    line.replaceChildren();
    if (jobRunning) line.append(Object.assign(document.createElement("span"), { className: "spinner" }));
    line.append(status.message || "");
    $("add-words").disabled = jobRunning;
    $("get-words").disabled = jobRunning;
  }

  async function pollJob() {
    let status;
    try {
      status = await api("/api/polish/run");
    } catch {
      setTimeout(pollJob, POLL_MS * 2);
      return;
    }
    const wasRunning = jobRunning;
    showJob(status);
    if (status.state === "running") {
      setTimeout(pollJob, POLL_MS);
      // Show cards as soon as they are saved, then their pictures as they are drawn.
      if (current === today) refreshToday();
    } else if (wasRunning) {
      await showDay(today);
      loadSettings();
    }
  }

  let refreshing = false;
  async function refreshToday() {
    if (refreshing) return;
    refreshing = true;
    try {
      const data = await api(`/api/polish/day/${today}`);
      const shown = $("cards").children.length;
      const drawn = $("cards").querySelectorAll(".art img").length;
      const ready = data.cards.filter((c) => c.image_url).length;
      if (data.cards.length !== shown || ready !== drawn) {
        $("cards").replaceChildren(...data.cards.map(renderCard));
        $("empty").hidden = data.cards.length > 0;
      }
    } catch {
      /* the next poll tries again */
    } finally {
      refreshing = false;
    }
  }

  async function startJob(extra) {
    try {
      const status = await api("/api/polish/run", { method: "POST", body: extra ? { extra } : {} });
      if (current !== today) location.hash = today;
      showJob(status);
      setTimeout(pollJob, POLL_MS);
    } catch (error) {
      notify(error.message);
    }
  }

  $("add-words").addEventListener("click", () => startJob(Number($("extra").value)));
  $("get-words").addEventListener("click", () => startJob(null));
  $("logout").addEventListener("click", async () => {
    await api("/api/logout", { method: "POST" }).catch(() => {});
    location.href = "/login";
  });

  // ---------- sound on/off (remembered on this device) ----------
  function showSoundSwitch() {
    const on = Boolean(sound) && sound.enabled();
    $("sound").textContent = on ? "🔊" : "🔇";
    $("sound").setAttribute("aria-pressed", String(on));
    $("sound").title = on ? "Sound on: tap a cartoon to hear it" : "Sound off";
  }
  if (sound) {
    $("sound").addEventListener("click", () => {
      sound.setEnabled(!sound.enabled());
      showSoundSwitch();
    });
    showSoundSwitch();
  } else {
    $("sound").hidden = true;
  }

  // ---------- navigation: the day lives in the address (#2026-12-06) ----------
  const go = (day) => { if (day) location.hash = day; };
  $("prev").addEventListener("click", () => go($("prev").dataset.day));
  $("next").addEventListener("click", () => go($("next").dataset.day));
  $("today").addEventListener("click", () => go(today));
  document.addEventListener("keydown", (event) => {
    if (event.target.closest("input, select, textarea") || location.hash.startsWith("#g")) return;
    if (event.key === "ArrowLeft" && !$("prev").disabled) go($("prev").dataset.day);
    if (event.key === "ArrowRight" && !$("next").disabled) go($("next").dataset.day);
  });
  const fromHash = () => (/^#\d{4}-\d{2}-\d{2}$/.test(location.hash) ? location.hash.slice(1) : "");
  window.addEventListener("hashchange", () => {
    if (!location.hash.startsWith("#g")) showDay(fromHash() || today); // #g... is the grammar tab
  });
  // What the grammar tab (grammar.js) reuses.
  window.Slowka = { api, notify, picture, storyToggle, markButtons, speak, canSpeak };

  (async function start() {
    const local = new Date();
    const localToday = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, "0")}-${String(local.getDate()).padStart(2, "0")}`;
    await showDay(fromHash() || localToday);
    if (!fromHash() && current !== today) await showDay(today); // the mini PC's date wins
    loadSettings();
    pollJob();
  })();
}
