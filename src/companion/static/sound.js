// Sound for the cartoons: a background ambience, timed sound effects, and the keyword and
// the Polish word spoken aloud. Everything is synthesised here with the Web Audio API and
// the device's own voices: no audio files. The soundtrack only names sounds from the fixed
// lists below (the server drops anything else), so it cannot make the page do anything but
// play these. The one thing fetched is a card's recorded voice, from the mini PC
// (/api/voice and /media/voice/...), when it has one: its keywords, its Polish word, then
// its story, in one file whose parts the server measured (card.voice_clips).
"use strict";
window.SlowkaSound = (() => {
  const KEY = "slowka.sound";
  const DURATION = 6.8; // seconds of ambience under a cartoon
  const VOICE_POLL_MS = 2000;
  const VOICE_WAIT_MS = 75000; // the longest wait for a first recording
  const REQUEST_MS = 20000; // one request to the mini PC
  const RECORDING_TEXT = "Recording the voice… (first time only)";
  const CLIP_WAIT_MS = 1500; // the longest a tap waits for a recording before using the device voice
  const CACHED = 4; // decoded recordings kept: one of 40 s is several MB
  let ctx = null;
  let master = null;
  let noise = null;
  let live = []; // sources to stop when another cartoon starts
  let timers = [];
  let media = null; // the <audio> fallback for a recording, while it plays
  let reading = null; // the story being read: { gen, done, ui }
  let generation = 0; // goes up on every stop(), so late answers know they are too late
  let voiceOff = false; // the server said the recorded voice is off: ask no more this page load
  let voiceLimit = false; // the server said today's limit is reached: no quiet requests from cartoons
  const told = new Set(); // "limit" / "error": their message is shown once per page load
  const buffers = new Map(); // recording URL -> { promise, buffer }, oldest first (see loadBuffer)
  const quiet = new Map(); // "kind:id" -> { waiting, looks, at }: a cartoon's quiet request (see prepare)
  let wordTaps = 0; // only the latest tap on a word's button plays its clip

  const enabled = () => localStorage.getItem(KEY) !== "off";

  // Browsers allow sound only after the person touched the page, so this runs in a tap.
  function unlock() {
    if (!enabled()) return false;
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      ctx = new AC();
      master = ctx.createGain();
      master.gain.value = 0.8;
      master.connect(ctx.destination);
      noise = ctx.createBuffer(1, ctx.sampleRate * 2, ctx.sampleRate);
      const data = noise.getChannelData(0);
      for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
      try {
        // iPhone: play even with the ring/silent switch on (Safari 17 and later).
        if (navigator.audioSession) navigator.audioSession.type = "playback";
      } catch {}
    }
    if (ctx.state === "suspended") ctx.resume();
    if ("speechSynthesis" in window) {
      // The first spoken word must also start inside a tap on some phones.
      const u = new SpeechSynthesisUtterance(" ");
      u.volume = 0;
      speechSynthesis.speak(u);
    }
    return true;
  }

  // ---------- building blocks ----------
  function envelope(t, peak, attack, hold, release, dest = master) {
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + attack);
    g.gain.setValueAtTime(peak, t + attack + hold);
    g.gain.exponentialRampToValueAtTime(0.0001, t + attack + hold + release);
    g.connect(dest);
    return g;
  }

  function run(source, t, seconds) {
    source.start(t);
    source.stop(t + seconds + 0.05);
    live.push(source);
    return source;
  }

  function tone(t, { type = "sine", from, to = from, dur = 0.2, vol = 0.3, attack = 0.005, dest }) {
    const o = ctx.createOscillator();
    o.type = type;
    o.frequency.setValueAtTime(from, t);
    if (to !== from) o.frequency.exponentialRampToValueAtTime(to, t + attack + dur);
    o.connect(envelope(t, vol, attack, 0, dur, dest));
    return run(o, t, attack + dur);
  }

  function hiss(t, { dur = 0.3, vol = 0.3, type = "bandpass", freq = 1000, to = freq, q = 1, attack = 0.005, hold = 0, dest }) {
    const s = ctx.createBufferSource();
    s.buffer = noise;
    s.loop = true;
    const f = ctx.createBiquadFilter();
    f.type = type;
    f.Q.value = q;
    f.frequency.setValueAtTime(freq, t);
    if (to !== freq) f.frequency.exponentialRampToValueAtTime(to, t + attack + hold + dur);
    s.connect(f);
    f.connect(envelope(t, vol, attack, hold, dur, dest));
    return run(s, t, attack + hold + dur);
  }

  function notes(t, list, opts) {
    for (const [dt, freq, dur] of list) tone(t + dt, { ...opts, from: freq, dur: dur ?? opts.dur });
  }

  const rand = (a, b) => a + Math.random() * (b - a);

  // ---------- one-shot effects ----------
  const EFFECTS = {
    pop: (t) => tone(t, { from: 400, to: 1200, dur: 0.08, vol: 0.4 }),
    boing: (t) => {
      const o = ctx.createOscillator();
      o.type = "triangle";
      o.frequency.setValueCurveAtTime(new Float32Array([180, 620, 260, 480, 300, 380]), t, 0.45);
      o.connect(envelope(t, 0.35, 0.005, 0.2, 0.25));
      run(o, t, 0.5);
    },
    whoosh: (t) => hiss(t, { dur: 0.35, vol: 0.35, freq: 300, to: 2500, q: 2, attack: 0.15 }),
    crash: (t) => {
      hiss(t, { dur: 1.2, vol: 0.45, type: "highpass", freq: 1200, attack: 0.002 });
      EFFECTS.thud(t);
    },
    splash: (t) => {
      hiss(t, { dur: 0.8, vol: 0.4, type: "lowpass", freq: 3000, to: 500, attack: 0.01 });
      EFFECTS.bubbles(t + 0.2);
    },
    thud: (t) => {
      tone(t, { from: 140, to: 40, dur: 0.3, vol: 0.6 });
      hiss(t, { dur: 0.1, vol: 0.3, type: "lowpass", freq: 400 });
    },
    zap: (t) => tone(t, { type: "sawtooth", from: 1500, to: 80, dur: 0.3, vol: 0.2 }),
    ding: (t) => {
      tone(t, { from: 1320, dur: 1.2, vol: 0.3 });
      tone(t, { from: 2640, dur: 0.8, vol: 0.1 });
    },
    drumroll: (t) => {
      for (let i = 0; i < 24; i++) hiss(t + i * 0.045, { dur: 0.05, vol: 0.08 + i * 0.008, freq: 1800, q: 0.8 });
    },
    tada: (t) => {
      tone(t, { type: "sawtooth", from: 523, dur: 0.12, vol: 0.15 });
      for (const f of [523, 659, 784, 1046]) tone(t + 0.16, { type: "sawtooth", from: f, dur: 0.9, vol: 0.08 });
    },
    sad_trombone: (t) =>
      notes(t, [[0, 392, 0.35], [0.4, 370, 0.35], [0.8, 349, 0.35], [1.2, 330, 1.0]], { type: "sawtooth", vol: 0.15 }),
    slide_up: (t) => tone(t, { from: 300, to: 1600, dur: 0.5, vol: 0.25 }),
    slide_down: (t) => tone(t, { from: 1600, to: 250, dur: 0.6, vol: 0.25 }),
    honk: (t) => {
      tone(t, { type: "square", from: 220, dur: 0.35, vol: 0.12 });
      tone(t, { type: "square", from: 277, dur: 0.35, vol: 0.12 });
    },
    bubbles: (t) => {
      for (let i = 0; i < 6; i++) tone(t + i * 0.09 + rand(0, 0.04), { from: rand(300, 600), to: rand(900, 1400), dur: 0.07, vol: 0.18 });
    },
    sizzle: (t) => hiss(t, { dur: 0.7, vol: 0.18, type: "highpass", freq: 4000, attack: 0.05, hold: 0.3 }),
    heartbeat: (t) => [0, 0.2, 0.8, 1.0].forEach((d, i) => tone(t + d, { from: i % 2 ? 60 : 80, to: 40, dur: 0.15, vol: 0.6 })),
    tick_tock: (t) => {
      for (let i = 0; i < 6; i++) tone(t + i * 0.25, { type: "square", from: i % 2 ? 900 : 1300, dur: 0.03, vol: 0.12 });
    },
    snore: (t) => {
      hiss(t, { dur: 0.5, vol: 0.25, type: "lowpass", freq: 300, attack: 0.5 });
      tone(t, { type: "sawtooth", from: 55, to: 70, dur: 0.5, vol: 0.06, attack: 0.5 });
    },
    applause: (t) => {
      for (let i = 0; i < 60; i++) hiss(t + rand(0, 1.6), { dur: 0.04, vol: 0.12, freq: rand(1500, 3000), q: 1.5 });
    },
    squeak: (t) => {
      tone(t, { from: 2000, to: 2600, dur: 0.08, vol: 0.12 });
      tone(t + 0.09, { from: 2500, to: 1900, dur: 0.08, vol: 0.12 });
    },
    rumble: (t) => hiss(t, { dur: 0.9, vol: 0.5, type: "lowpass", freq: 120, attack: 0.3, hold: 0.3 }),
    gulp: (t) => {
      tone(t, { from: 320, to: 110, dur: 0.14, vol: 0.4 });
      tone(t + 0.18, { from: 260, to: 90, dur: 0.12, vol: 0.3 });
    },
    sparkle: (t) => notes(t, [[0, 1568], [0.07, 2093], [0.14, 2637], [0.21, 3136], [0.28, 4186]], { dur: 0.35, vol: 0.12 }),
    footsteps: (t) => {
      for (let i = 0; i < 4; i++) hiss(t + i * 0.28, { dur: 0.08, vol: 0.4, type: "lowpass", freq: 600 });
    },
    knock: (t) =>
      [0, 0.18, 0.36].forEach((d) => {
        tone(t + d, { from: 190, to: 120, dur: 0.08, vol: 0.5 });
        hiss(t + d, { dur: 0.04, vol: 0.3, type: "lowpass", freq: 1500 });
      }),
    cash: (t) => {
      hiss(t, { dur: 0.12, vol: 0.3, type: "highpass", freq: 3000 });
      tone(t + 0.12, { from: 2637, dur: 0.6, vol: 0.18 });
      tone(t + 0.12, { from: 3520, dur: 0.6, vol: 0.12 });
    },
    alarm: (t) => {
      for (let i = 0; i < 6; i++) tone(t + i * 0.16, { type: "square", from: i % 2 ? 660 : 880, dur: 0.14, vol: 0.1 });
    },
  };

  // ---------- backgrounds ----------
  function bus(t, d, vol) {
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol, t + 0.6);
    g.gain.setValueAtTime(vol, t + d - 0.8);
    g.gain.exponentialRampToValueAtTime(0.0001, t + d);
    g.connect(master);
    return g;
  }

  function bed(t, d, dest, { type = "lowpass", freq = 800, q = 0.7 } = {}) {
    const s = ctx.createBufferSource();
    s.buffer = noise;
    s.loop = true;
    const f = ctx.createBiquadFilter();
    f.type = type;
    f.frequency.value = freq;
    f.Q.value = q;
    s.connect(f);
    f.connect(dest);
    run(s, t, d);
    return f;
  }

  function wobble(t, d, rate, depth, param) {
    const o = ctx.createOscillator();
    o.frequency.value = rate;
    const g = ctx.createGain();
    g.gain.value = depth;
    o.connect(g);
    g.connect(param);
    run(o, t, d);
  }

  function swell(dest, base) {
    const g = ctx.createGain();
    g.gain.value = base;
    g.connect(dest);
    return g;
  }

  const AMBIENCES = {
    none: () => {},
    sea: (t, d) => {
      const g = swell(bus(t, d, 0.3), 0.6);
      bed(t, d, g, { freq: 700 });
      wobble(t, d, 0.18, 0.4, g.gain);
    },
    rain: (t, d) => bed(t, d, bus(t, d, 0.16), { type: "highpass", freq: 1500 }),
    wind: (t, d) => {
      const f = bed(t, d, bus(t, d, 0.35), { type: "bandpass", freq: 500, q: 1.5 });
      wobble(t, d, 0.2, 300, f.frequency);
    },
    city: (t, d) => {
      bed(t, d, bus(t, d, 0.35), { freq: 200 });
      tone(t + 2.6, { type: "square", from: 330, dur: 0.25, vol: 0.03 });
      tone(t + 4.9, { type: "square", from: 294, dur: 0.3, vol: 0.03 });
    },
    crowd: (t, d) => {
      const g = swell(bus(t, d, 0.28), 0.7);
      const f = bed(t, d, g, { type: "bandpass", freq: 800, q: 0.8 });
      wobble(t, d, 3.1, 0.25, g.gain);
      wobble(t, d, 0.7, 200, f.frequency);
    },
    kitchen: (t, d) => {
      bed(t, d, bus(t, d, 0.1), { type: "highpass", freq: 3500 });
      for (let i = 0; i < 4; i++) tone(t + 0.8 + i * 1.4 + rand(0, 0.5), { from: rand(2500, 4000), dur: 0.25, vol: 0.04 });
    },
    night: (t, d) => {
      for (let s = 0.2; s < d - 0.5; s += 0.55) {
        for (let k = 0; k < 3; k++) tone(t + s + k * 0.05, { from: 4500, dur: 0.03, vol: 0.035 });
      }
    },
    birds: (t, d) => {
      for (let i = 0; i < 8; i++) {
        const s = t + rand(0.3, d - 1);
        tone(s, { from: rand(2200, 3000), to: rand(3500, 4500), dur: 0.1, vol: 0.05 });
        tone(s + 0.14, { from: rand(2200, 3000), to: rand(3500, 4500), dur: 0.08, vol: 0.04 });
      }
    },
    party: (t, d) => {
      for (let s = 0; s < d - 0.3; s += 0.5) {
        tone(t + s, { from: 110, to: 45, dur: 0.18, vol: 0.3 });
        hiss(t + s + 0.25, { dur: 0.04, vol: 0.05, type: "highpass", freq: 7000 });
      }
    },
    office: (t, d) => {
      const b = bus(t, d, 0.5);
      tone(t, { from: 60, dur: d, vol: 0.03, attack: 0.3, dest: b });
      tone(t, { from: 120, dur: d, vol: 0.015, attack: 0.3, dest: b });
      for (let i = 0; i < 14; i++) hiss(t + rand(0.3, d - 0.5), { dur: 0.02, vol: 0.06, type: "highpass", freq: 3000 });
    },
    circus: (t, d) => {
      const melody = [523, 659, 784, 659, 523, 587, 659, 523];
      for (let s = 0, i = 0; s < d - 0.3; s += 0.25, i++) {
        if (i % 2 === 0) tone(t + s, { type: "triangle", from: i % 4 === 0 ? 131 : 196, dur: 0.2, vol: 0.1 });
        tone(t + s, { type: "triangle", from: melody[i % melody.length], dur: 0.18, vol: 0.05 });
      }
    },
  };

  // ---------- spoken words ----------
  const LANGS = { italian: "it-IT", english: "en-GB", polish: "pl-PL", spanish: "es-ES", french: "fr-FR", german: "de-DE", portuguese: "pt-PT" };

  function utterance(text, language, rate, pitch = 1) {
    const lang = LANGS[String(language || "").toLowerCase()];
    if (!lang || !text) return null;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = lang;
    const code = lang.slice(0, 2);
    const voice = speechSynthesis.getVoices().find((v) => v.lang && v.lang.toLowerCase().startsWith(code));
    if (voice) u.voice = voice;
    u.rate = rate;
    u.pitch = pitch;
    return u;
  }

  // "POLLO" -> "Pollo": some voices spell out words written in capitals letter by letter.
  function speakable(text) {
    const t = String(text).trim();
    return /\p{Ll}/u.test(t) ? t : t.charAt(0) + t.slice(1).toLowerCase();
  }

  function say(text, language, at, rate) {
    if (at == null || !text || !("speechSynthesis" in window)) return;
    const words = speakable(String(text).replace(/\s*\(.*?\)\s*/g, " ")); // "bava (drool)" -> "bava"
    timers.push(
      setTimeout(() => {
        const u = utterance(words, language, rate);
        if (u) speechSynthesis.speak(u);
      }, at * 1000 + 50),
    );
  }

  // ---------- reading the story aloud, with expression ----------
  // Device voices only let us change speed and pitch, so the expression comes from the
  // text: sentence by sentence, the keywords (written in CAPITALS) slower and higher,
  // exclamations and quoted lines livelier. Then the example in Polish and its translation.
  const KEYWORD = /(\p{Lu}{2,}(?:['’]\p{Lu}+)*)/u;

  function guessLanguage(text) {
    // Only for older cards that did not record their language.
    const t = ` ${String(text).toLowerCase()} `;
    const count = (re) => (t.match(re) || []).length;
    const italian = count(/\s(il|lo|la|gli|le|un|una|che|di|del|della|con|per|sono|è)\s/g);
    const english = count(/\s(the|an|and|of|with|his|her|is|are|to)\s/g);
    return italian >= english ? "Italian" : "English";
  }

  function storyLines(text, language) {
    const lines = [];
    const sentences = String(text).match(/[^.!?…]+(?:[.!?…]+[»"”)]*|$)/g) || [String(text)];
    for (const sentence of sentences.map((s) => s.trim()).filter(Boolean)) {
      const lively = /[!«“"]/.test(sentence);
      sentence.split(KEYWORD).forEach((piece, i) => {
        if (!piece.trim()) return;
        const keyword = i % 2 === 1; // split() puts the captured keywords at odd places
        lines.push({
          text: keyword ? speakable(piece) : piece,
          language,
          rate: keyword ? 0.8 : lively ? 1.05 : 0.95,
          pitch: keyword ? 1.35 : lively ? 1.2 : 1.0,
        });
      });
    }
    return lines;
  }

  // `ui` (optional) is how the story box talks: status(text) for the line under the story,
  // notify(text) for the page's notice. onDone is called once, when the reading ends or is
  // stopped (the device voice did the same through cancel()'s onerror).
  function readStory(card, onDone = () => {}, ui = {}) {
    stop();
    if (!enabled() || !card.scene) return onDone();
    let called = false;
    const gen = generation;
    reading = { gen, ui, done: () => { if (!called) { called = true; onDone(); } } };
    const target = voiceTarget(card);
    if (card.voice_url) playRecording(card, card.voice_url, gen);
    else if (target && !voiceOff && "fetch" in window) askForVoice(card, target, gen);
    else deviceVoice(card, gen);
  }

  const current = (gen) => reading !== null && reading.gen === gen;

  function finish(gen) {
    if (!current(gen)) return; // a reading that was stopped already said it was done
    const r = reading;
    reading = null;
    if (r.ui.status) r.ui.status("");
    r.done();
  }

  function showStatus(gen, text) {
    if (current(gen) && reading.ui.status) reading.ui.status(text);
  }

  // Today's reading with the device's voices: the story, then the example and its translation.
  function deviceVoice(card, gen) {
    if (!current(gen)) return;
    showStatus(gen, "");
    if (!("speechSynthesis" in window)) return finish(gen);
    const language = card.story_language || guessLanguage(card.scene);
    const lines = storyLines(card.scene, language);
    if (card.example_pl) lines.push({ text: card.example_pl, language: "Polish", rate: 0.85, pitch: 1 });
    if (card.example_translation) lines.push({ text: card.example_translation, language, rate: 1, pitch: 1 });
    const utterances = lines.map((l) => utterance(l.text, l.language, l.rate, l.pitch)).filter(Boolean);
    if (!utterances.length) return finish(gen);
    const last = utterances[utterances.length - 1];
    last.onend = () => finish(gen);
    last.onerror = () => finish(gen);
    // A short pause first: some browsers drop an utterance spoken right after cancel().
    timers.push(setTimeout(() => {
      if (current(gen)) utterances.forEach((u) => speechSynthesis.speak(u));
    }, 80));
  }

  // ---------- the recorded voice (made once on the mini PC, then replayed) ----------
  // Word cards are asked for by their id; a grammar lesson passes { kind, id } as card.voice.
  function voiceTarget(card) {
    if (card.voice && card.voice.kind && card.voice.id != null) return card.voice;
    return card.id != null ? { kind: "word", id: card.id } : null;
  }

  // The recording's parts, as the server found them when it recorded:
  // { keywords: [[start, end], ...], word: [start, end], story_at } in seconds, or null when
  // it could not tell them apart (then the story is the whole file and the cartoon keeps
  // the device voice).
  const span = (p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite) && p[0] >= 0 && p[1] > p[0];
  function clipsOf(card) {
    const c = card.voice_url ? card.voice_clips : null;
    if (!c || typeof c !== "object" || !Array.isArray(c.keywords) || !c.keywords.every(span) || !span(c.word)) return null;
    return c;
  }

  // What the cartoon says on its beats: the chain's keywords (older cards: one keyword).
  const cartoonKeywords = (card) => (card.sound_parts ? card.sound_parts.map((p) => p.keyword) : [card.sound_alike]);

  // The clips the cartoon can use: one per keyword it says, or null (then the device voice).
  function cartoonClips(card) {
    const clips = clipsOf(card);
    return clips && clips.keywords.length === cartoonKeywords(card).length ? clips : null;
  }

  function storyAt(card) {
    const c = card.voice_url ? card.voice_clips : null;
    return c && Number.isFinite(c.story_at) && c.story_at > 0 ? c.story_at : 0;
  }

  // An answer `ready` from /api/voice, written onto the card for every later use.
  function keep(card, answer) {
    card.voice_url = answer.url;
    card.voice_clips = answer.clips && typeof answer.clips === "object" ? answer.clips : null;
  }

  // Called on a tap on a cartoon, before it starts: resolves (true when the keyword clips
  // are ready) within CLIP_WAIT_MS, so picture and sound still start together. A card with
  // a soundtrack but no recording yet asks for one, quietly, once per page load; later
  // taps look (one GET each, not more often than every 5 s) whether it is done.
  async function prepare(card) {
    if (!ctx || !enabled() || !("fetch" in window)) return false;
    const work = (async () => {
      if (!card.voice_url) {
        const target = voiceTarget(card);
        if (!target || voiceOff || voiceLimit) return false;
        const key = `${target.kind}:${target.id}`;
        // The POST asks for the recording; while the server still answers "recording", the
        // next tap looks (one GET), and later taps look again at most every 5 s: a recording
        // takes about 20 s, and a card must not stay on the device voice until a reload.
        const before = quiet.get(key);
        if (before && !(before.waiting && (before.looks === 0 || Date.now() - before.at >= 5000))) return false;
        quiet.set(key, { waiting: false, looks: 0, at: Date.now() }); // asking: taps meanwhile do nothing
        const answer = await askServer(target, before ? "GET" : "POST");
        const state = answer ? answer.state : "error";
        const waiting = state === "recording" || state === "none";
        quiet.set(key, { waiting, looks: before ? before.looks + 1 : 0, at: Date.now() });
        if (state === "off") voiceOff = true;
        if (state === "limit") voiceLimit = true;
        if (state !== "ready" || typeof answer.url !== "string" || !answer.url) return false;
        keep(card, answer);
      }
      if (!cartoonClips(card)) return false; // the cartoon would use the device voice anyway
      return Boolean(await loadBuffer(card.voice_url));
    })();
    return Boolean(await within(work, CLIP_WAIT_MS));
  }

  // The word's own button: its Polish clip from the recording. Resolves false when the
  // device voice must say it instead (no clips, or the recording not at hand in time).
  async function sayWord(card) {
    const clips = clipsOf(card);
    if (!clips || !ctx || !enabled()) return false;
    const tap = ++wordTaps;
    const gen = generation;
    const buffer = await within(loadBuffer(card.voice_url), CLIP_WAIT_MS);
    if (buffer && ctx.state !== "running") await within(Promise.resolve(ctx.resume()).catch(() => {}), 500);
    if (tap !== wordTaps || gen !== generation) return true; // another tap, or everything stopped
    if (!buffer || ctx.state !== "running") return false;
    slice(buffer, ctx.currentTime + 0.02, clips.word);
    return true;
  }

  const pause = (ms) => new Promise((resolve) => timers.push(setTimeout(resolve, ms)));

  // fetch with a time limit; `read` turns the response into what is wanted (its JSON, its
  // bytes) under the same limit, since a body can stall after its headers came. null
  // instead of an error.
  async function fetchQuietly(path, init, read) {
    const controller = "AbortController" in window ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), REQUEST_MS) : 0;
    try {
      const response = await fetch(path, { credentials: "same-origin", ...init, signal: controller ? controller.signal : undefined });
      return response.ok ? await read(response) : null;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  // The server's answer { state, url, message }, or null when it could not be had.
  async function askServer(target, method) {
    const json = (response) => response.json();
    const answer =
      method === "POST"
        ? await fetchQuietly("/api/voice", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Companion": "1" },
            body: JSON.stringify({ kind: target.kind, id: target.id }),
          }, json)
        : await fetchQuietly(`/api/voice?kind=${encodeURIComponent(target.kind)}&id=${encodeURIComponent(target.id)}`, {}, json);
    return answer && typeof answer.state === "string" ? answer : null;
  }

  async function askForVoice(card, target, gen) {
    const deadline = Date.now() + VOICE_WAIT_MS;
    let answer = await askServer(target, "POST");
    for (;;) {
      if (!current(gen)) return; // closed, or another story was opened, while we waited
      const state = answer ? answer.state : "";
      if (state === "ready" && typeof answer.url === "string" && answer.url) {
        keep(card, answer); // the next time is instant
        return playRecording(card, answer.url, gen);
      }
      if (state !== "recording" || Date.now() >= deadline) break;
      showStatus(gen, RECORDING_TEXT);
      await pause(VOICE_POLL_MS); // never resolves if stop() clears it: then nothing follows
      if (!current(gen)) return;
      answer = await askServer(target, "GET");
    }
    const state = answer ? answer.state : "";
    if (state === "off") voiceOff = true; // no key on the mini PC: the device voice, as before
    if (state === "limit") voiceLimit = true;
    if ((state === "limit" || state === "error") && answer.message && !told.has(state)) {
      told.add(state);
      if (reading.ui.notify) reading.ui.notify(String(answer.message));
    }
    deviceVoice(card, gen);
  }

  // Through the Web Audio context the first tap unlocked: on the iPad only that context may
  // start sound long after the tap, as when a first recording took a minute.
  async function playRecording(card, url, gen) {
    let running = false;
    if (ctx) {
      if (ctx.state !== "running") {
        try {
          await Promise.race([ctx.resume(), new Promise((resolve) => setTimeout(resolve, 1000))]);
        } catch {}
      }
      running = ctx.state === "running";
    }
    if (!current(gen)) return;
    let started = false;
    const at = storyAt(card);
    try {
      started = running ? await playBuffer(url, gen, at) : await playElement(url, gen, at);
    } catch {}
    if (!started && current(gen)) deviceVoice(card, gen);
  }

  function decode(bytes) {
    // The callback form too: older Safari has no promise from decodeAudioData.
    return new Promise((resolve, reject) => {
      const promise = ctx.decodeAudioData(bytes, resolve, reject);
      if (promise && promise.catch) promise.catch(reject);
    });
  }

  // The decoded recording, or null. Kept for the cartoon, the word's button and the story,
  // which all play parts of the same file; at most CACHED of them, the least used dropped.
  function loadBuffer(url) {
    const entry = buffers.get(url);
    if (entry) {
      buffers.delete(url); // to the end: used most recently
      buffers.set(url, entry);
      return entry.promise;
    }
    const fresh = {};
    fresh.promise = (async () => {
      try {
        const bytes = await fetchQuietly(url, {}, (response) => response.arrayBuffer());
        fresh.buffer = bytes ? await decode(bytes) : null;
      } catch {
        fresh.buffer = null;
      }
      if (!fresh.buffer && buffers.get(url) === fresh) buffers.delete(url); // the next tap tries again
      trim();
      return fresh.buffer;
    })();
    buffers.set(url, fresh);
    trim();
    return fresh.promise;
  }

  // The least used decoded recordings dropped beyond CACHED. One still downloading is kept,
  // or a tap meanwhile would fetch the same file again.
  function trim() {
    for (const [url, entry] of buffers) {
      if (buffers.size <= CACHED) break;
      if (entry.buffer) buffers.delete(url);
    }
  }

  // A decoded recording already at hand, without waiting.
  function cachedBuffer(url) {
    const entry = buffers.get(url);
    return entry && entry.buffer ? entry.buffer : null;
  }

  // `promise`'s value, or null when it takes longer than `ms`.
  const within = (promise, ms) =>
    Promise.race([promise, new Promise((resolve) => setTimeout(() => resolve(null), ms))]);

  // One part of a recording, at `when` on the context's clock; stop() silences it.
  function slice(buffer, when, [from, to]) {
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(master);
    source.start(when, from, to - from);
    live.push(source);
    // Off the list once it has played, so a finished clip does not keep its whole
    // decoded recording alive after the cache has dropped it.
    source.onended = () => { live = live.filter((s) => s !== source); };
    return source;
  }

  async function playBuffer(url, gen, at = 0) {
    try {
      const buffer = await loadBuffer(url);
      if (!buffer || !current(gen)) return false; // too late: the story was closed meanwhile
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(master);
      source.onended = () => finish(gen);
      showStatus(gen, "");
      source.start(0, at < buffer.duration ? at : 0);
      live.push(source);
      reading.source = source; // for stopStory()
      return true;
    } catch {
      return false;
    }
  }

  // The last try before the device voice: a plain <audio>, when the context cannot run.
  function playElement(url, gen, at = 0) {
    return new Promise((resolve) => {
      let started = false;
      const audio = new Audio(at > 0 ? `${url}#t=${at}` : url); // a media fragment: start at the story
      const fail = () => {
        clearTimeout(timer);
        if (media === audio) media = null;
        audio.pause();
        if (started) finish(gen);
        else resolve(false);
      };
      const timer = setTimeout(fail, REQUEST_MS);
      media = audio;
      audio.onended = () => {
        if (media === audio) media = null;
        finish(gen);
      };
      audio.onerror = fail;
      Promise.resolve(audio.play()).then(() => {
        clearTimeout(timer);
        if (!current(gen)) {
          audio.pause();
          return resolve(true);
        }
        started = true;
        showStatus(gen, "");
        resolve(true);
      }, fail);
    });
  }

  // ---------- playing ----------
  function stop() {
    generation += 1;
    timers.forEach(clearTimeout);
    timers = [];
    for (const source of live) {
      try {
        source.stop();
      } catch {}
    }
    live = [];
    if (media) {
      media.pause();
      media = null;
    }
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    if (reading) finish(reading.gen);
  }

  // Only the story being read, for a word spoken on its own (words.js speak()). The device
  // voice's cancel() used to end the story by itself; a recording plays through Web Audio,
  // which cancel() does not reach. The cartoon's own sound goes on, as before.
  function stopStory() {
    if (!reading) return;
    const r = reading;
    if (r.source) {
      try {
        r.source.stop();
      } catch {}
      live = live.filter((s) => s !== r.source);
    }
    if (media) {
      media.pause();
      media = null;
    }
    finish(r.gen); // a wait, a poll or a late file for it now finds it gone and does nothing
  }

  // Call when the cartoon's picture has (re)started, so both run on the same clock.
  function play(track, card) {
    stop();
    if (!track || !ctx || !enabled()) return;
    const t0 = ctx.currentTime + 0.05;
    const length = Math.max(DURATION, (track.word_at || 0) + 1.5);
    (AMBIENCES[track.ambience] || AMBIENCES.none)(t0, length);
    for (const effect of track.effects || []) {
      if (EFFECTS[effect.sound] && typeof effect.at === "number") EFFECTS[effect.sound](t0 + effect.at);
    }
    // Each keyword of the chain is spoken when its bubble appears (older cards: one keyword),
    // in the recorded voice when the recording is decoded already (prepare()), else by the
    // device. A clip that runs past the next one's beat is not cut: speech is never chopped.
    const keywords = cartoonKeywords(card);
    const times = Array.isArray(track.keywords_at) ? track.keywords_at : [track.keyword_at];
    const clips = cartoonClips(card);
    const buffer = clips ? cachedBuffer(card.voice_url) : null;
    if (buffer) {
      loadBuffer(card.voice_url); // marks it as used most recently
      keywords.forEach((word, i) => { if (typeof times[i] === "number") slice(buffer, t0 + times[i], clips.keywords[i]); });
      if (typeof track.word_at === "number") slice(buffer, t0 + track.word_at, clips.word);
      return;
    }
    keywords.forEach((word, i) => say(word, card.sound_alike_language, times[i], 0.95));
    say(card.polish, "Polish", track.word_at, 0.8);
  }

  function setEnabled(on) {
    localStorage.setItem(KEY, on ? "on" : "off");
    if (!on) stop();
  }

  return { enabled, setEnabled, unlock, play, prepare, stop, stopStory, readStory, sayWord };
})();
