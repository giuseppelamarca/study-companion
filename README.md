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
| 3b · Pen layer: draw over a page with mouse or pen | Next |
| 4 · PDFs: a viewer inside the extension, with marks and the pen | After the pen layer |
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
the page itself you can mark passages, add notes to them, and find them again days later.
Sessions and marks are kept on the mini PC, so any computer with the extension sees them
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
missing. The server drops any sound name that is not on the list.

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
the pages you have open, so they get the new page script (marks); the panel also adds it
to a page when you open that page's session. The version on the card shows which one you
run (0.4.0 brings marks).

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
on the page stays in the list, shown as not found. Every "More detail", question and mind
map sends the marked passages and their notes along, so the answers lean on what you
found important.

How a mark is found again: it is stored as the exact text plus about 60 characters before
and after it. On each visit the page text is searched for the quote, and where it appears
more than once, the place whose surroundings match best wins. If the page changed so much
that the quote is gone, the mark is listed as not found. Pages that load their text late
are searched again as they change.

To know whether a page has a session, the extension fetches the list of studied addresses
(`/api/study/urls`) at most once a minute and looks the page up itself, so the mini PC is
not told every page you open. Marks of one page live in `study_marks` in the database,
with a `kind` and a JSON `anchor` so pen strokes and PDF pages can be added later; deleting
a session deletes its marks.

The study companion runs on your Claude plan by default (`STUDY_BACKEND=subscription`),
signed in with the same `CLAUDE_CODE_OAUTH_TOKEN` as the Polish job: nothing is billed per
request, and each turn counts against your plan's usage limits, shared with Claude Code.
Turns are logged with what they would cost on the API, marked "(plan)", so you can see the
usage, but they do not count toward the daily money cap: the worst case on the plan is
reaching its usage limit, not a bill. Set `STUDY_BACKEND=api` to bill `ANTHROPIC_API_KEY`
instead; then the cap applies.

Limits of this version: PDFs are not read yet (phase 4); a page over 400,000 characters is
refused, so select the part you want and use "Study only the text I selected"; one session
answers one request at a time. Marks work on web pages only (not on PDFs, not inside text
fields or editors), and need Chrome 105 or later to be painted.

## Daily use

With Docker, put `docker compose run --rm companion` in front of the arguments. With
systemd, run `sudo -u companion env COMPANION_DATA_DIR=/var/lib/study-companion
/opt/study-companion/.venv/bin/companion` from `/opt/study-companion`.

| Command | What it does |
| --- | --- |
| `companion polish run` | Generate today's words and draw their pictures, plus up to five grammar cartoons. Safe to repeat: a complete day is skipped, a half-finished day is topped up |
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

`tests/browser/run.sh` checks the marks in a real (headless) Chrome with the unpacked
extension: painting, finding marks again after a reload or a page change, the Mark bar,
and the panel's list. It runs entirely in Docker against a throwaway server with seeded
sessions, never the real one, and needs the image (`docker compose build web`) and
`ghcr.io/puppeteer/puppeteer`.
