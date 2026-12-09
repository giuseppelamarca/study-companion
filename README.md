# Study companion and Polish vocabulary

Backend for the mini PC, plus the Chrome extension for the study companion. This version
covers the shared foundation, the Polish tool in text only, and the first study companion
phase.

| Phase | Status |
| --- | --- |
| 0 · Foundation: isolated service, secrets, cost log and daily cap | Done, except private access (Tailscale), which is set up on the mini PC itself |
| 1 · Polish words, text only: daily job, word cards, word memory in SQLite | Done |
| 2 · Words page in the browser, animated pictures drawn by Claude, prompt caching | Done |
| 3 · Study companion in Chrome: side panel, overview, more detail, questions | Done |
| 3a · Marks: highlight passages on a web page, with notes, kept with the session | Done |
| 3b · Pen layer: draw on a page with a pen, the mouse or a finger; sessions open their page | Done |
| 3c · A saved copy of each page, for when the live page is gone or needs a login | Done |
| 4 · PDFs: a viewer inside the extension, with marks and the pen | Done |
| 5 · Mind maps, linking the two tools | Later |

## What it does

Each morning `companion polish run` asks Claude for the cards of your new words. Each card
has the word, translation, part of speech, an example sentence, and a mnemonic: the word is
split into its spoken parts, each part gets a keyword from a language you speak that
sounds like it, and a little story meets the keywords in order and ends on the meaning.
Claude then draws the story as a short cartoon with sound. Cards go into SQLite, and words
you already have are never picked again. A second tab teaches the grammar the same way.

The study companion is a Chrome side panel. "Study this page" sends the page text to the
mini PC, which answers with a short overview: what the topic is, the key terms, what to
expect. "More detail" goes one level deeper each time. You can ask a question, and if you
select a passage on the page first, the question is about that passage. While you read
the page itself you can mark passages, add notes to them, draw on it with a pen, the mouse
or a finger, and find it all again days later: clicking a session takes you back to its
page with your marks and ink on it. Each studied page is also saved as a PDF, printed from
your own tab, so you can still read, mark and draw on it when the page needs a sign-in,
changes or is gone; PDFs are studied the same way and open in the same viewer. Sessions,
marks, ink and copies are kept on the mini PC, so any computer with the extension sees them
and can carry on.

## The words page

The mini PC serves a page, **Słówka**, that you open in any browser: today's words, each
with a six-second cartoon of its mnemonic scene, a button to hear the word (your phone's
Polish voice), and Knew it / Shaky / Forgot buttons. The arrows go back through earlier
days. Words due for review appear at the top as quick flashcards. At the bottom: the
words-per-day slider and a button to get more words now.

The cartoons are drawn by Claude as animated SVG drawings, one request per word, so they
need no other service or key. Each plays in three beats: the setup, the sound-alike
bursting in with the keyword in a bubble, and a punchline that shows the meaning, ending
on the Polish word in a banner. It plays silently when its card scrolls into view; **tap
it to play it with sound**: a background for the place, sound effects timed to the
action, the keyword spoken in its language when it appears and the Polish word spoken
when it lands in the banner. The 🔊 button at the top switches sound off and on for that
device. The story and the example sentence start hidden, so you can first try to recall
them: the round button in the "Sounds like" box shows them and reads them aloud, the story
with its keywords slower and higher and its exclamations livelier, then the example in
Polish and its translation. With "reduce motion" turned on in your phone or browser you
see the last frame only. The drawings are cleaned before they are stored (no scripts, no links), and the page
shows them only as images.

The sound needs no audio files either. Claude writes a short soundtrack with each cartoon,
naming sounds from a fixed list (`AMBIENCES` and `EFFECTS` in `polish/art.py`), and the
page synthesises them in the browser (`static/sound.js`); the spoken words use your
phone's own voices, so install the Polish and Italian voices in its settings if they are
missing. The server drops any sound name that is not on the list. With the natural voice
(below), the keywords and the Polish word come from the same recording as the story.

### The natural voice for the stories

The stories can be read by a natural voice instead of your phone's: Google's Gemini 3.8
Flash TTS, the voice you can try in AI Studio. It reads the story with expression, small
gasps and laughs where the joke needs them, then the Polish example and its translation.
The text on the page stays exactly as it is: the gasps and laughs live only in a hidden
**voice script** the voice reads.

How it works:

- **The voice script.** Claude (the same backend as the Polish job, logged as
  `voice-script` in `companion costs`) cuts the story into one to four parts where the mood
  changes, gives each a short delivery style ("solemn documentary voice", "breathless
  panic") and adds a few vocal tags such as `<gasp>`, `<short pause>` or `<laugh>`, only
  from the list Google documents. The server then checks that the script, without its tags,
  is the story word for word, capitals and punctuation included. If it is not, or Claude
  fails, the story is read as it is in one lively voice. The code is in
  `src/companion/voice/` (`script.py`, `director.py`, `gemini.py`, `clips.py`, `service.py`).
- **One recording per card.** The free tier allows only ten requests a day, so one request
  records everything a card needs, in this order: each keyword of the cartoon's chain on
  its own ("Pollo." and a long pause), the Polish word (for a grammar lesson, its first
  example), then the story, the Polish example and its translation. It is saved once as a
  WAV file next to the cartoons (`media/voice/` in the data folder, about 2 MB for 40
  seconds) and replayed from the file after that. Rewrite a story, change the keyword chain
  or the voice, and it is recorded again the next time.
- **Cutting it.** When the recording is saved, the server finds where each part is from the
  silences between them (`clips.py`: the pause after a keyword is longer than the one
  between two sentences) and gives the page the times with the recording's URL. The story
  button plays from where the story starts; a cartoon tapped with sound plays each keyword
  and the word on its beat, in the same voice, instead of the phone's. If the recording
  does not have the expected shape (too few pauses, a part too short or too long), nothing
  is cut: the recording is still kept, the story button plays it from the very start
  (keywords first), the cartoon of that card keeps the phone's voice, and the log has one
  warning with the card's id. `companion voice status` counts such recordings; `companion
  voice record --again ID` tries one again. With `VOICE_KEYWORDS=off` only the story is
  recorded, as before.
- **Ahead of time.** The web service records today's words by itself, one after the other,
  as soon as they are saved (while their cartoons are still being drawn), so opening a
  story plays it at once. It records only today's words, stops at the daily limit and goes
  on by itself when the limit ends; a word that fails is tried once more half an hour
  later, then left to you (also across restarts of the service). `VOICE_AHEAD=off` turns
  this off.
- **On the page.** The round button plays the recording. A story without one (an older
  word, a grammar lesson) is recorded the first time you open it or tap its cartoon with
  sound ("Recording the voice… (first time only)", about twenty seconds); meanwhile, or
  whenever something goes wrong, the phone's voice reads it as before.
- **The daily job** (`companion polish run`, if you run one) records up to 20 older stories
  after its words; today's words it leaves to the web service, so that no word is recorded
  twice (with `VOICE_AHEAD=off` it records them itself). A problem with the voice never
  makes the words job fail.

**Free tier, and what Google does with the text.** On Google's free tier the voice costs
nothing, within daily limits (it starts again each day at midnight Pacific time). In
exchange, Google may use what you send to improve its products, and people at Google may
read it. Only the stories, their keywords, the Polish word, the Polish example and its
translation are sent: they hold nothing personal. Your learner note, your settings and anything else never leave the mini
PC. The server also stops at `VOICE_MAX_PER_DAY` recordings a day, in case the key is ever
on a paid plan.

The free tier allows **10 recordings a day** for this voice (seen in December 2026; the
number is shown at aistudio.google.com/rate-limit). When it is used up the page says when
the voice is back, the phone's voice reads the other stories meanwhile, and the daily job
simply records fewer: the new words first. Ten new words a day therefore use the whole
free allowance; with fewer, what is left records the older stories you open. A key on Google's paid tier has no such limit
(about one cent a story in 2026, about two from January 2027) and Google does not use its text.

**Set it up.**

1. Sign in at [Google AI Studio](https://aistudio.google.com) with a Google account and
   choose **Get API key**, then **Create API key**. Leave billing off to stay on the free
   tier.
2. Put the key in `.env` on the mini PC: `GEMINI_API_KEY=...` (like the other keys, it
   lives only there: never in git, the page or a log).
3. Restart the service (`docker compose up -d web`) and check it:
   `docker compose run --rm companion voice check`. It says whether the key is there (never
   the key itself), which voice the name in `VOICE_NAME` turned into, which request form and audio
   format Google accepted, and records one short test sentence into the data folder.

Without a key, or with `VOICE=off`, nothing changes: the phone's voice reads the stories as
before and nothing is sent to Google.

The voice is chosen by name (`VOICE_NAME`, default `Puck`). One of the 30 standard voices
(Kore, Puck, Charon...) is used as it is; another name, such as `Fola`, is looked up in
Google's voice library once and remembered. If it cannot be found, `VOICE_FALLBACK_NAME`
(default `Puck`) is used and the log says so.

### Where the daily words come from

The app ships with a pool of several hundred words chosen in advance, with their level
(B1, B2, C1) and an Italian gloss: `src/companion/polish/data/pool/`, one file per level
and theme. Each day the job takes the next words at your level from the pool, as many as
the words-per-day slider says, and Claude writes their cards: the keyword chain (a
sound-alike for every part of the word), the story and the cartoon. When the pool has no
words left at your level, Claude chooses the words itself, as before. `companion polish
pool` shows how many are waiting.

### The grammar tab

The second tab, **Gramatyka**, teaches the grammar with the same idea. Each lesson is one
rule: a one-line summary, a short explanation, tables of forms, examples you can hear, the
typical traps for an Italian speaker, and the mnemonic: a chain of keywords that sound
like the endings or particles to remember, a story that meets them in order and ends by
showing what the rule is for, and a cartoon of that story with sound. The story is hidden
until you tap the round button, which also reads it aloud. Knew it / Shaky / Forgot work
as for the words, and "★ To review" in the section list collects the lessons whose day
has come.

The lessons ship with the app as files (`src/companion/polish/data/grammar/`, one per
section, written in Italian), so they cost nothing to show. Only the cartoons are drawn on
your mini PC: `companion grammar draw` draws the missing ones, and the daily job draws five
more each morning until every lesson has one. `python3 src/companion/polish/content.py`
checks every lesson and pool file after you edit them.

### Open it from your phone or another computer

1. In `.env`, set `COMPANION_BIND` to the mini PC's address on your home network, for
   example `COMPANION_BIND=192.168.68.134`, and set `COMPANION_ACCESS_TOKEN` to a long
   random string.
2. Restart the service: `sudo docker compose up -d web`.
3. On your phone, open `http://192.168.68.134:8765` and enter the access token once.

If you'd rather not type a token, set `COMPANION_NO_TOKEN_ON_HOME_NETWORK=yes` and leave
the token empty. This is allowed only when `COMPANION_BIND` is a home network or
Tailscale address. Anyone on your Wi-Fi can then open the page and add words, spending
up to the daily budget.

That works at home. To open it from anywhere, install Tailscale on the mini PC and your
phone, then use the mini PC's Tailscale address instead.

Your home network address can change. Reserve it for the mini PC in your router.

## Where to read the Claude API parts

| File | What it shows |
| --- | --- |
| `src/companion/polish/pipeline.py` | The tool-use loop written by hand: request, `tool_use` blocks, running the tool, `tool_result` blocks, stop reasons |
| `src/companion/polish/cards.py` | A strict tool schema (structured output) and the checks the schema cannot express |
| `src/companion/costs.py` | Reading `usage` from each response, pricing it, and the daily cap |
| `tests/test_sdk_roundtrip.py` | The exact JSON the SDK sends on turn one and turn two |
| `src/companion/polish/art.py` | Structured output (JSON schema) and prompt caching on a fixed system prompt |
| `src/companion/polish/svgsafe.py` | Treating model output as untrusted before a browser sees it |
| `src/companion/study/agent.py` | The same job done with the Agent SDK: options, the message stream, resuming a session |
| `src/companion/study/service.py` | Running agent turns in the background and logging their cost |
| `src/companion/polish/subscription.py` | The Polish requests through Claude Code on your Claude plan: Agent SDK options, structured output with `output_format`, checking which credential Claude Code used |

## Set up on the mini PC

You need an API key from the Claude Console (a separate account from claude.ai). It goes
in `.env` on the mini PC and nowhere else.

```bash
cp .env.example .env
```

Then edit `.env`. The Polish job runs on your Claude plan by default
(`POLISH_BACKEND=subscription`), like any other Claude Code agent on the mini PC. Make a
long-lived token once, on any computer where you are signed in to Claude Code:

```bash
claude setup-token
```

Put the token it prints in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`. The Polish requests then
count against your plan's usage limits, shared with your own Claude Code use, instead of
the API bill. To use the API instead, set `POLISH_BACKEND=api`. The study companion still
uses `ANTHROPIC_API_KEY`, so set that too if you use it.

Choose one of the two ways to run it.

### Option A: Docker

```bash
docker compose build
```

```bash
docker compose run --rm companion polish run
```

The container runs as an unprivileged user with a read-only filesystem. Its only writable
place is the `companion-data` volume. To run it daily, point a host timer or cron entry at
the second command.

### Option B: system user and systemd timer

```bash
sudo useradd --system --home /opt/study-companion --shell /usr/sbin/nologin companion
sudo mkdir -p /opt/study-companion /var/lib/study-companion
sudo cp -r . /opt/study-companion
sudo python3 -m venv /opt/study-companion/.venv
sudo /opt/study-companion/.venv/bin/pip install /opt/study-companion
sudo chown -R companion:companion /var/lib/study-companion
sudo chown root:companion /opt/study-companion/.env
sudo chmod 640 /opt/study-companion/.env
sudo cp deploy/systemd/polish-daily.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now polish-daily.timer
```

The job runs at 06:30, or at the next boot if the mini PC was off. The unit can write only
to `/var/lib/study-companion`. Run it once by hand to check:

```bash
sudo systemctl start polish-daily.service
```

```bash
journalctl -u polish-daily.service -n 20
```

## Study companion

Start the web service on the mini PC:

```bash
docker compose up -d web
```

With systemd, install `deploy/systemd/companion-web.service` the same way as the Polish
timer and enable it with `sudo systemctl enable --now companion-web.service`.

By default it listens on `127.0.0.1:8765`, which only the mini PC itself can reach. To use
it from your other computers:

1. Install Tailscale on the mini PC and on each computer.
2. Set `COMPANION_ACCESS_TOKEN` in `.env` to a long random string.
3. Docker: in `docker-compose.yml`, replace `127.0.0.1:8765:8765` with
   `<mini PC Tailscale address>:8765:8765`. systemd: set `COMPANION_HOST` to that address.
4. Restart the service.

The service refuses to start on a network address without a token.

Install the extension on each computer:

1. Open `chrome://extensions` and turn on Developer mode.
2. Choose "Load unpacked" and pick the `extension` folder.
3. Click the extension's icon to open the side panel. The first time, it asks for the mini
   PC's address (`http://<Tailscale address>:8765`) and the access token.

After pulling a new version (`git pull`), update the extension on each computer: open
`chrome://extensions` and press the reload arrow on the Study Companion card. Then reload
the pages you have open, so they get the new page scripts (marks and ink); the panel also
adds them to a page when you open that page's session. The version on the card shows which
one you run (0.4.0 brought marks, 0.5.0 the pen, 0.6.0 saved copies and PDFs, 0.6.6 the
mind map made from the marks). 0.6.0 adds
the `debugger` permission, which printing a tab to PDF needs; Chrome may list it as "Access
the page debugger backend".

If you pull and forget the reload, the panel is new but the rest of the extension is still
the old one: no pen tab on the page, and "No copy saved". From 0.6.1 the panel says so at
the top ("… is in its folder, but Chrome is still running …") until you reload it.

Restarting Chrome is not the same as that reload: Chrome then reads the new manifest but can
keep running the old background worker. With a 0.4.0 worker under 0.6.2, text marks worked
and every pen stroke was refused. From 0.6.3 the worker says which version it is; the page
does not send a stroke to another version ("Study Companion is updated, but Chrome is not
running all of it yet"), and the panel repairs it when it opens: it reloads the extension
once by itself (the panel closes; open it again and reload your pages), and if the old
worker is still there it says what to do by hand.

### Marks

Once a page has a study session, select text on the page and a small bar appears next to
it: press "Mark", or a colour, and the passage is painted and saved with the session. The
next time you open the page, a day or a week later, on this computer or another, the marks
are painted again. Nothing needs to be open for that: a small script (`extension/marks.js`)
runs on every page, stays idle unless the page has a session, and paints with the
browser's Custom Highlight API, so the page itself is never changed.

The session view in the side panel lists the marks under "Marks", in page order. Click a
mark to scroll the page to it; each one can get a note, a different colour, a question
("Ask" sends the passage like a selection) or be deleted. A mark whose text is no longer
on the page stays in the list, shown as not found. Every "More detail" and question sends
the marked passages and their notes along, so the answers lean on what you found
important. The mind map is made from the marks themselves (see below).

How a mark is found again: it is stored as the exact text plus about 60 characters before
and after it. On each visit the page text is searched for the quote, and where it appears
more than once, the place whose surroundings match best wins. If the page changed so much
that the quote is gone, the mark is listed as not found. Pages that load their text late
are searched again as they change.

To know whether a page has a session, the extension fetches the list of studied addresses
(`/api/study/urls`) at most once a minute and looks the page up itself, so the mini PC is
not told every page you open. Marks of one page live in `study_marks` in the database,
with a `kind` (`text` or `ink`) and a JSON `anchor`; deleting a session deletes its marks
and ink.

### The mind map

The mind map is made from your marks: you choose what goes in it by marking, and the model
only names things. Press "Mind map" in the session (side panel or iPad page):

- In the middle: the session's title.
- Around it: the headings your marked passages are under, in page order, each named by a
  keyword ("Image token cost: Calculate before you commit" becomes "Image token cost").
  Hover over one for the whole heading.
- Under each heading: its marked passages, in page order, each named by a keyword taken
  from the passage, in the colour you marked it in. Hover over one (or tap it, on the
  iPad) for the whole marked text and your note. Click it to go to the passage on the page
  or, when it is not there, on the copy (a passage on neither says so).
- Passages with no heading found above them go under "Other marks", at the end.

Press it again later in the session ("Update map", or "Update map (2 new)" when you have
marked more since): new marks are added in their place, deleted marks are gone (at once,
without pressing), and keywords already written stay as they are, so the map never
reshuffles. Notes and colours always show as they are now. The map appears at once with the
first words of each passage, and the keywords follow a few seconds later ("Writing
keywords…"); you can keep asking questions meanwhile. In the side panel the map sits
between the marks and the conversation, with a small picture ("Open full size" opens it in
a tab: drag, zoom, click a passage to read it and "Show the passage"); on the iPad it is a
list of headings to open, and a tap on a passage shows it in full with "Open in the PDF".

The heading of a passage is found when you mark it: the nearest heading above it on the
page (h1 to h6 or an ARIA heading), else a short line above it in bold or in larger type;
headings that are hidden (another screen of a course) are passed over, and so is what sits
in a menu, a sidebar, a button or a row of tabs, and a frame with no
heading of its own takes the one above the frame when it is of the same site. On the saved
copy, the PDF's larger lines count as headings. Marks made before 0.6.6 get their heading
the first time you press "Mind map" with their page or copy open. Marks made on the iPad
copy keep the PDF's headings; the order there is the order you marked in.

The keywords are written by the model chosen in Settings, at low effort, in a short request
of its own: it is not part of the conversation and costs little (a few marks per update;
the first map of a long session is one or two requests). They are in the language of the
passage. With no marks yet, the button explains how to mark, and offers "Draft a map from
the conversation instead": the older map, drawn by the model from the whole conversation,
which shows as a message. Maps drawn that way before still open in the conversation.

### The pen

Once a page has a session, a small ✎ tab sits at its right edge. Press it, the Draw button
in the side panel, or Alt+Shift+D (change it at `chrome://extensions/shortcuts`), and draw
mode is on: the pointer draws, with a mouse, a pen (its pressure sets the line's width) or
a finger. A bar at the top of the page has four ink colours, a fine and a bold line, an
eraser that rubs out whole strokes, Undo (or Ctrl+Z) and Done (or Esc). The mouse wheel
still scrolls. With draw mode off the ink stays on the page but takes no clicks: links,
buttons and selecting text work as before. Every stroke is saved with the session as soon
as it is drawn and is drawn again on every later visit, on any computer.

A text mark with a note gets a small "note" tag at the end of its passage on the page:
point at it or click it to read the note there.

Clicking a session in the panel's list now takes you to its page: its tab if it is open in
this window, else a new tab, with the marks and ink on it. The 💬 button next to it opens
only the conversation, and the address at the top of a session goes to the page too. The
panel lists the ink under "Drawings" (strokes made within a minute of each other make one
drawing), with the text they are by: Show scrolls the page to one and makes it glow, ✕
deletes it. "More detail", questions and mind maps get the text next to each drawing
("Pen drawing on or next to …") with your marks; the drawing itself is not sent.

How ink stays in place: web pages reflow (a narrower window, a zoom, a different font
size), so a stroke is not stored as page coordinates. Its points are kept relative to one
origin, and the origin is tied to what the stroke was drawn on: the character of the page
text nearest to the middle of the stroke (found again on later visits like a text mark),
scaled with that character's height; or, for a stroke on a picture, video, canvas or
drawing, that element, scaled with its width. Only when neither is there does a stroke use
its position in the document. Checked in headless Chrome: a circle round a word stays round
it when the window gets narrow and the word moves to another line; a stroke on a picture
shrinks with the picture.

A stroke the mini PC did not take is never lost without a word. It stays on the page
faded and dashed, a red "N strokes not saved" label with "Try again" sits under the ✎ tab
(with draw mode on or off), the panel says the same under "Marks", with the server's reason
(for example "anchor.text.h: Input should be less than or equal to 2000"), and Chrome asks
before you leave the page while a stroke is unsaved or still being saved. A save under
way finishes even if you close the tab, because the extension's background worker makes
it. If the mini PC refuses a stroke because of the text or element it is tied to, the
extension sends it again with only its place in the document, so it is kept (0.6.2).

Where it still drifts:

- A stroke follows one character. Circles round a word, ticks and margin notes follow well.
  A long underline or a box round a whole paragraph follows its middle: when the lines
  break differently it no longer covers the same words. A margin note stays beside its
  line, so when the window gets so narrow that the margin is gone, it lands over the text.
- If the text a stroke is tied to is gone from the page, the stroke is drawn where it was
  in the document, and the panel says so.
- Ink shown on the other surface (the live page's on the saved copy, or the other way
  round) follows the same one character, in a layout with other line breaks and font
  size: the more a stroke reaches beyond the word it was drawn by, the further it can
  drift.
- On pages that scroll inside a box rather than as a whole (app-like pages), the ink
  catches up one frame late while scrolling. Ink is only clipped to such a box when the
  box fills a good part of the window, so ink near a small scrolling box (a code block)
  can show over the page when the box scrolls.
- Ink drawn over an iframe (a course player from another site) is tied to the frame as a
  whole and does not follow the frame's own scrolling. Draw mode works in the top page
  only.
- Pages drawn on a canvas (Google Docs, some viewers) have no text to tie strokes to:
  strokes keep their place on the canvas element and scale with it, nothing finer.

### Saved copies and PDFs

Pages change, disappear, or need a sign-in that this computer does not have. So when you
study a page, the panel also prints it to a PDF from your own tab, where you are signed in,
and keeps it on the mini PC with the session (Settings: "Save a copy of each page I study",
on by default). Under the address at the top of a session, the panel says whether there is
a copy: "Open saved copy" shows it, "Save a copy now" (or "Save again") makes one for a
session that has none, going to the page first. While it prints, Chrome shows "Study
Companion started debugging this browser" for a moment: printing a tab to PDF goes through
Chrome's debugger API, the same as "Save as PDF".

The copy holds the whole page, also when its text scrolls inside a box instead of the
window (course sites and web apps, where the lesson scrolls under a fixed header and beside
a side bar) or sits in a frame, from the same site or another (0.6.5; before, Chrome
printed only what such a box or frame showed on screen, so the copy had the outer frame and
the first screenful). For the moment of printing, in your tab: every box that scrolls up
and down, in every frame and inside open shadow roots, grows to its content, with what
holds it; each frame gets a width that fits a printed sheet and is made as tall as its
page, the innermost first; bars fixed to the window are printed once
at the top (those at the bottom, like cookie notices, are left out) instead of on every
page; pictures that load late are loaded, and boxes are scrolled through once for content
that loads as you scroll. The window keeps its size and the page its screen style
meanwhile, so a page that redraws itself for a narrow window or for print is not set off.
Then the page is put back as it was, scroll positions included, and its own scripts are
told to look again (a resize); you see it change for a second or two. A page that scrolls
the usual way prints as it always did, and there a box that hides its overflow (a cropped
picture, a clamped teaser, a carousel) stays as it is. If the tab goes to another page
meanwhile, no copy is kept and the panel says so.

What still cannot be captured: lists that keep only the rows on screen in the page
(long feeds, some tables and readers) print only those rows; sliders and carousels that
scroll sideways keep showing their current slide; in an app shell (a window that does not
scroll) a small box that hides its overflow stays cut; a frame is measured with the screen
style of the page inside, so one whose print style shows more than the screen is cut at
the bottom, and one wider than a sheet makes Chrome shrink the page; a frame is cut where the sheets end, so
a line of a framed page can be split between two sheets; a frameset page and closed frames
(ones the browser does not let extensions into) print as before. If the whole page would
come to more than 60 MB, the copy is printed the old way, and the panel says so. Copies
saved before 0.6.5 may hold only the first screen of such a page: open the page and press
"Save again" in the session to capture it anew.

The copy opens in a page of the extension (`copy.html`), drawn with PDF.js (version 4.10.38,
copied into `extension/vendor/pdfjs`, nothing loaded from the internet). Its text lies over
the pages, so it can be selected, marked and asked about, and you can draw on it as on the
live page (the ✎ tab, the panel's Draw button, or Alt+Shift+D). Text marks belong to the
session, not to a surface: a passage marked on the live page is painted on the copy
wherever its text is found, and the other way round. Ink belongs to what it was drawn on,
and is also shown on the other one when it can be tied to text there (0.6.4). A stroke on
the copy is tied to the PDF page it is on, so on the copy it stays exactly in place at any
zoom, and also to the text next to it. A stroke on the live page that was drawn by text is
drawn on the copy at the same character, scaled with that character's height, and a stroke
on the copy is drawn on the live page the same way. The print and the live page lay their
text out differently (font size, line breaks), so a circle round a word or a note beside a
line lands on the same words there, but a long underline can cover other words where the
lines break differently (see "Where it still drifts"). A stroke on a picture, one with only
its place on the page, or one whose text is not on the other surface (the word and some of
the text round it) is not drawn there; it is kept and listed. Strokes drawn on the copy
before 0.6.4 were tied only to their PDF page, so they stay on the copy. The panel's list says "Drawing on the page" or "Drawing on the saved
copy". When the other surface is in front it adds "Shown here too, by its text." or "Only
on the page." (or "Only on the saved copy."). The eraser rubs out a stroke shown from the
other surface everywhere, and Undo brings it back as it was. The panel's marks, Show and
Draw work on whichever of the two is in front. Show goes to a drawing on the surface in
front when it is shown there.

Why a PDF and not a snapshot of the page (MHTML): Chrome only shows an MHTML file opened
from the disk, so the extension could not show one without rebuilding the page itself, and
it would still reflow like the live page, which is what makes ink drift. A PDF has a fixed
layout, so ink on it stays exactly where it was drawn, at any zoom; its text is real text,
so marks work on it; and the same viewer shows PDFs you study.

A PDF is studied like a page: open it in Chrome and press "Study this page". The panel
downloads it (with your cookies), reads its text with PDF.js for the overview, keeps the
PDF itself as the session's copy and opens it in the viewer, where you mark and draw on it.
Clicking a PDF session opens the viewer, since Chrome's own PDF viewer takes no page
scripts.

What a copy does not have: it is the page as Chrome prints it, so the site's print style
applies (menus and ads are often left out, and now and then something else), pictures that
load only when you scroll to them may still be missing on a page that scrolls the usual
way, and videos and interactive parts are still pictures. Words broken across two lines in the print are not found by marks made on
the live page. In the viewer, draw mode covers the zoom buttons: press Done to zoom, or use
Ctrl and + or −. A PDF that is only scanned pictures has no text and is refused; a PDF
opened from the disk needs "Allow access to file URLs" for Study Companion in
`chrome://extensions`. Copies are kept in `data/copies/<session>.pdf` (60 MB at most) and
deleted with their session.

The study companion runs on your Claude plan by default (`STUDY_BACKEND=subscription`),
signed in with the same `CLAUDE_CODE_OAUTH_TOKEN` as the Polish job: nothing is billed per
request, and each turn counts against your plan's usage limits, shared with Claude Code.
Turns are logged with what they would cost on the API, marked "(plan)", so you can see the
usage, but they do not count toward the daily money cap: the worst case on the plan is
reaching its usage limit, not a bill. Set `STUDY_BACKEND=api` to bill `ANTHROPIC_API_KEY`
instead; then the cap applies.

Limits of this version: a page over 400,000 characters is refused, so select the part you
want and use "Study only the text I selected" (a PDF is studied whole); one session answers
one request at a time. Marks and ink work on web pages and on saved copies and PDFs in the
viewer (marks not inside text fields or editors), and marks need Chrome 105 or later to be
painted.

### On the iPad (no extension)

Safari on the iPad cannot run the extension, so the mini PC serves a page for it:
`http://<mini PC address>:8765/study` (on the home network, for example
`http://192.168.68.134:8765/study`), also reached from the "Study" tab of the words page.
Add it to the Home Screen from the Share menu if you like.

- The list of your study sessions. Open one to read its conversation, ask a question, or
  press "More detail" or "Mind map", as in the side panel. The mind map of your marks is a
  list of headings; tap a passage for its whole text, your note and "Open in the PDF" (or
  "Open in the copy").
- "Open the web page" opens the page the session was made from in a new tab (a session of
  a PDF from the iPad has none).
- "Open the PDF" or "Open saved copy" shows the session's saved copy in the same viewer as
  on the PC. Select text to mark it (the Mark button comes up under the selection), add a
  note to it, and draw with ✎: with the Apple Pencil (with pressure) or a finger. Once the
  Pencil has been used, a finger scrolls instead of drawing, and a hand resting on the
  screen while the Pencil is down does nothing. Use − and + to zoom while drawing.
- The session page lists your marks and drawings: notes, colours, "Ask" about a passage,
  delete; "Show" goes to a drawing on the copy. A drawing made on the live page on the PC
  says "Also on the copy, by its text." and has Show when it was drawn by text, and
  "Only on the page, on the PC." otherwise.
- "Study a PDF" reads a PDF from the iPad (Files), starts a session with its text and keeps
  the PDF as the session's copy.
- Everything is the same data as on the PC: marks, notes and strokes made on the iPad show
  in the extension, and the other way round. Ink drawn on the live page shows on the copy
  where its text is found there (circles and notes by a word land on the same word), and ink
  drawn on the copy next to text shows on the live page.

Limits: a session made on the PC without a saved copy only shows its conversation (save a
copy from the side panel on the PC); a live web page cannot be studied from the iPad; it
needs iPadOS 17.4 or later (highlights are painted from 17.2); Safari does not warn when
you close the tab with a stroke not saved, so watch for the red "not saved" bar (Back and
Ask on the page do ask first). The page uses the extension's own files from `extension/`,
which the image copies in (`COMPANION_EXTENSION_DIR`), so rebuild the image after
updating the extension.

## Daily use

With Docker, put `docker compose run --rm companion` in front of the arguments. With
systemd, run `sudo -u companion env COMPANION_DATA_DIR=/var/lib/study-companion
/opt/study-companion/.venv/bin/companion` from `/opt/study-companion`.

| Command | What it does |
| --- | --- |
| `companion polish run` | Generate today's words and draw their pictures, plus up to five grammar cartoons, then (with a Gemini key) records the new stories and up to 20 older ones. Safe to repeat: a complete day is skipped, a half-finished day is topped up |
| `companion polish draw` | Draw pictures for any cards that have none (for example after a failed run) |
| `companion polish draw --word uparty` | Draw a word's cartoon again, even if it has one (repeat `--word` for more) |
| `companion polish remake` | Write again, with a keyword chain, every card that has none, and draw its new cartoon; the review progress stays. `--word uparty` remakes one card |
| `companion polish pool` | How many pool words are waiting at each level, and the next ones |
| `companion grammar list` | The grammar sections, their lessons (`--lessons`) and how many have a cartoon |
| `companion grammar draw` | Draw the cartoons of the lessons that have none (`--section ID`, `--limit N`; `--lesson ID` draws one again) |
| `companion polish run --extra 3` | Three more words today |
| `companion polish today` | Today's cards and the words due for review |
| `companion polish mark herbata knew` | Record a review: `knew`, `shaky` or `forgot` |
| `companion polish words-per-day 8` | The slider: new words per day, 1 to 20 (default 5) |
| `companion polish import-known words.txt` | Load words you already know, one per line, so they are skipped |
| `companion costs` | Estimated API spend per day against the cap, and the Claude plan requests beside it |
| `companion voice check` | Check the natural voice: key present (yes/no), the voice found, one short test recording (`--text "..."` to say something else) |
| `companion voice record` | Record the stories that have no recording yet, newest words first, then the grammar lessons (`--limit N`, `--kind word` or `grammar`; `--again ID` records a word id or lesson id again). Each line says whether the keywords were cut ("3 keywords + word") or not ("keywords not cut") |
| `companion voice status` | How many stories are recorded, waiting and failed, how many recordings have keywords that could not be cut, and today's recordings against the limit |

Add `-v` before the subcommand to log every tool call.

## Settings

All in `.env`; see `.env.example` for the full list.

- `POLISH_BACKEND` (default `subscription`): `subscription` runs the Polish requests
  through Claude Code on your Claude plan with `CLAUDE_CODE_OAUTH_TOKEN`; `api` uses the
  Messages API and `ANTHROPIC_API_KEY`. On the plan, the code checks that Claude Code
  really signed in with the plan and stops if it would use an API key instead.
- `POLISH_MODEL` (default `claude-opus-5-5`) and `POLISH_EFFORT` (default `medium`).
- `POLISH_TRANSLATION_LANGUAGE` (default `English`) and `POLISH_MNEMONIC_LANGUAGES`
  (default `Italian, English`): the language of translations and scenes, and where
  sound-alikes come from. Setting both to your first language keeps everything in one
  language you think in.
- `COMPANION_DAILY_BUDGET_USD` (default `2.00`; each cartoon is roughly 10 to 30 cents of
  API tokens): a cap on money spent through `ANTHROPIC_API_KEY`. It is checked before every
  request billed to the API key, so a run can exceed it by at most one request. Costs are
  estimated from token counts; the Console has the billed amount. Requests on the Claude
  plan are logged too, marked `(plan)`, at what they would cost on the API, but they are
  never capped and never count toward it: the plan bills nothing per request, and the
  worst case is reaching the plan's usage limit.
- `STUDY_MAP_LABELS` (default `ai`): `off` names the mind map's headings and passages by
  their first words and never asks the model.
- `STUDY_MAP_MODEL` (default empty: the study model chosen in Settings) and
  `STUDY_MAP_EFFORT` (default `low`): the model and effort that write the mind map's
  keywords.
- `GEMINI_API_KEY` (default empty; `GOOGLE_API_KEY` also works): the key for the natural
  voice. Empty: no natural voice.
- `VOICE` (default `on`): `off` switches the natural voice off even with a key.
- `VOICE_NAME` (default `Puck`) and `VOICE_FALLBACK_NAME` (default `Puck`): the voice, and
  the standard voice used when the name cannot be found.
- `VOICE_MODEL` (default `gemini-3.8-flash-tts`).
- `VOICE_KEYWORDS` (default `on`): each recording begins with the cartoon's keywords and the
  Polish word, cut out for the cartoon (always WAV, since the cut needs the raw sound).
  `off` records the story alone.
- `VOICE_FORMAT` (default `wav`): only used with `VOICE_KEYWORDS=off`. `mp3` makes files a
  third of the size; if Google refuses MP3, WAV is used instead.
- `VOICE_SCRIPT` (default `ai`): `plain` never asks Claude for a voice script and reads each
  story as it is, in one lively voice. `VOICE_SCRIPT_MODEL` (default empty: `POLISH_MODEL`)
  and `VOICE_SCRIPT_EFFORT` (default `low`) choose who writes the scripts.
- `VOICE_AHEAD` (default `on`): the web service records today's words before you open
  them. `off`: a story is recorded only when it is opened.
- `VOICE_MAX_PER_DAY` (default `150`): recordings made per day at most.
  `VOICE_BACKFILL_PER_DAY` (default `20`): older stories the daily job records after the
  new words.
- `CLAUDE_FALLBACKS` (default `on`). If the model declines a request for policy reasons,
  the API retries it on Anthropic's recommended fallback model. This is a beta feature;
  set it to `off` to use only the stable Messages endpoint.

## Development

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/pytest
```

The tests never call the real API. Most use a scripted fake client or agent. Two files run
the real SDKs against a local stand-in server: `test_sdk_roundtrip.py` (Messages API) and
`test_agent_sdk_roundtrip.py` (Agent SDK, which starts its bundled Claude Code program, so
it takes a few seconds).

`tests/browser/run.sh` checks the marks and the pen in a real (headless) Chrome with the
unpacked extension: painting, finding marks again after a reload or a page change, the Mark
bar, drawing with the mouse and a pen with pressure, strokes tied to text and pictures,
undo, the eraser, clicks going through the ink with draw mode off, ink after a reload and
in a narrower window, the panel's list, Draw button and sessions that open their page,
saving a copy (printing the tab to PDF), the whole page in the copy (an app shell, nested
boxes, frames of the same site and of another, lazy pictures, fixed and sticky headers, and
the page as it was afterwards), the copy viewer with marks and ink on it and its zoom,
studying a PDF, and the mind map: headings kept with new marks (h2, role=heading, bold or
larger lines, frames, the copy's PDF), the map of a lesson like the one in the screenshot,
its tooltips, going to a passage, and an update that keeps the keywords. It runs entirely in Docker against a throwaway server with seeded
sessions, never the real one, and needs the image (`docker compose build web`) and
`ghcr.io/puppeteer/puppeteer`.

`tests/web/run.sh` checks the iPad page the same way, in headless Chrome made to look like
an iPad (touch, a pen with pressure, both orientations) and reached by a host name so it is
not a secure context, like plain http on the home network: the list, a session, notes and
colours, the copy viewer with marks, notes, the pen, finger and palm, a refused save,
"Ask", the mind map (tap a passage, "Open in the PDF", an update, a deleted mark),
uploading a PDF, 44-pixel controls, and no errors, blocked content or outside requests.
`tests/web/webkit.sh` runs the main iPad checks in WebKit. In all three the throwaway
server writes the mind map's keywords with a fake model (`tests/browser/fake_model.py`),
which writes down what it was asked. Run one at a time.
