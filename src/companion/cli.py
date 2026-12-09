"""Command line entry point: `companion ...`."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from datetime import date
from pathlib import Path

from . import costs, db
from .config import Settings, load_env_file
from .polish import art, content, grammar, pipeline, review, subscription
from .voice import gemini
from .voice import script as voice_script
from .voice import service as voice


def _print_card(row: sqlite3.Row) -> None:
    print(f"  {row['polish']}  ({row['part_of_speech']})  =  {row['translation']}")
    print(f"      {row['example_pl']}")
    print(f"      {row['example_translation']}")
    if row["sound_alike"]:
        print(f"      Sounds like: {row['sound_alike']} ({row['sound_alike_language']})")
    print(f"      Scene: {row['scene']}")


def cmd_init(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    print(f"Database ready at {settings.db_path}")
    return 0


def cmd_polish_run(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    # Imported here so the other commands work without the SDK being importable.
    import anthropic

    today = args.date or date.today()
    client = _client(settings)
    try:
        result = pipeline.run_daily(conn, client, settings, today, extra=args.extra)
    except costs.BudgetExceeded as exc:
        # Not a failure: the job is paused until tomorrow.
        print(f"Paused: {exc}")
        return 0
    except subscription.SubscriptionError as exc:
        print(f"Run failed: {exc}", file=sys.stderr)
        return 1
    except pipeline.PipelineError as exc:
        print(f"Run failed: {exc}", file=sys.stderr)
        if settings.art and not args.no_pictures:
            _draw(conn, client, settings, today, day=None)  # for the cards saved before it stopped
        return 1
    except anthropic.AuthenticationError:
        print("Run failed: the API key was rejected. Check ANTHROPIC_API_KEY.", file=sys.stderr)
        return 1
    except anthropic.RateLimitError:
        print("Run failed: still rate limited after retries. Try again later.", file=sys.stderr)
        return 1
    except anthropic.APIStatusError as exc:
        print(f"Run failed: API error {exc.status_code}: {exc.message}", file=sys.stderr)
        return 1
    except anthropic.APIConnectionError:
        print("Run failed: could not reach the API. Check the network.", file=sys.stderr)
        return 1

    if result.skipped:
        print(f"Today's {result.target} words are already there. Use --extra N for more.")
    else:
        print(
            f"Saved {len(result.saved)} word(s) in {result.api_calls} API call(s), "
            f"about ${result.cost_usd:.4f}: {', '.join(result.saved)}"
        )
    code = 0
    if not args.no_pictures and settings.art:
        # Every card still without a picture, including any left over from earlier days.
        code = _draw(conn, client, settings, today, day=None)
        # And a few grammar cartoons a day, until every lesson has one.
        _draw_grammar(conn, client, settings, today, limit=GRAMMAR_CARTOONS_PER_RUN, quiet=True)
    _record_voices(conn, client, settings, today)
    return code


def _record_voices(conn: sqlite3.Connection, client, settings: Settings, today: date) -> None:
    """The stories of today's words, then a few older ones, read by the natural voice.
    Whatever happens here never fails the words job: one line says how it ended."""
    if not voice.active(settings):
        return
    try:
        result = voice.record_daily(conn, settings, today, client=client)
    except Exception as exc:  # noqa: BLE001 - the words are what this job is for
        logging.getLogger(__name__).warning("Voice step failed", exc_info=True)
        print(f"Voice: stopped ({type(exc).__name__}).")
        return
    line = f"Voice: recorded {len(result.recorded)} story(ies)."
    if result.stopped:
        line += f" Stopped: {result.stopped}"
    print(line)


GRAMMAR_CARTOONS_PER_RUN = 5


def _draw_grammar(
    conn: sqlite3.Connection,
    client,
    settings: Settings,
    today: date,
    section: str | None = None,
    only: list[str] | None = None,
    limit: int | None = None,
    quiet: bool = False,
) -> int:
    import anthropic

    try:
        pictures = grammar.draw_lessons(
            conn, client, settings, today, section=section, only=only, limit=limit,
            progress=None if quiet else lambda lesson_id: print(f"  drew {lesson_id}", flush=True),
        )
    except costs.BudgetExceeded as exc:
        print(f"Grammar cartoons paused: {exc}")
        return 0
    except (anthropic.APIError, subscription.SubscriptionError) as exc:
        print(f"Grammar cartoons failed: {exc}", file=sys.stderr)
        return 1
    if pictures.drawn:
        print(f"Drew {len(pictures.drawn)} grammar cartoon(s), about ${pictures.cost_usd:.4f}.")
    for lesson_id, reason in pictures.failed.items():
        print(f"No cartoon for {lesson_id}: {reason}", file=sys.stderr)
    if not pictures.drawn and not pictures.failed and not quiet:
        print("Every lesson already has a cartoon.")
    return 1 if pictures.failed and not pictures.drawn else 0


def cmd_grammar_list(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    state = grammar.states(conn)
    total = drawn = 0
    for section in grammar.sections():
        ids = [lesson["id"] for lesson in section["lessons"]]
        have = sum(1 for i in ids if i in state and state[i]["image_path"])
        total, drawn = total + len(ids), drawn + have
        print(f"  {section['id']:<24} {len(ids):>3} lessons, {have:>3} with a cartoon   {section['title']}")
        if args.lessons:
            for lesson in section["lessons"]:
                print(f"      {lesson['id']:<36} {lesson['level']}  {lesson['title']}")
    print(f"{total} lessons, {drawn} with a cartoon.")
    return 0


def cmd_grammar_draw(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    if args.limit is not None and args.limit < 1:
        print("--limit must be 1 or more", file=sys.stderr)
        return 2
    known = [section["id"] for section in grammar.sections()]
    if args.section and args.section not in known:
        print(f"No section '{args.section}'. Sections: {', '.join(known)}", file=sys.stderr)
        return 2
    return _draw_grammar(
        conn, _client(settings), settings, date.today(),
        section=args.section, only=args.lesson, limit=args.limit,
    )


def cmd_polish_pool(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    known = set(db.known_words(conn))
    pool = content.load_pool()
    level = db.get_level(conn)
    for name in content.LEVELS:
        words = [w for w in pool if w["level"] == name]
        if words:
            waiting = sum(1 for w in words if w["polish"] not in known)
            mark = "  <- your level" if name == level else ""
            print(f"  {name}: {waiting} waiting of {len(words)}{mark}")
    upcoming = pipeline.pick_from_pool(conn, args.next)
    if upcoming:
        print("Next: " + ", ".join(w["polish"] for w in upcoming))
    else:
        print(f"No pool words left at level {level}: Claude chooses the daily words.")
    return 0


def cmd_polish_remake(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    import anthropic

    words = args.word or [row["polish"] for row in db.cards_without_chain(conn)]
    if not words:
        print("Every card already has a keyword chain. Use --word WORD to remake one anyway.")
        return 0
    if args.batch < 1:
        print("--batch must be 1 or more", file=sys.stderr)
        return 2
    client = _client(settings)
    today = date.today()
    failed = 0
    print(f"Remaking {len(words)} card(s), {args.batch} at a time.", flush=True)
    for start in range(0, len(words), args.batch):
        batch = words[start : start + args.batch]
        try:
            result = pipeline.remake_cards(conn, client, settings, batch, today)
        except costs.BudgetExceeded as exc:
            print(f"Paused: {exc}")
            return 0
        except (pipeline.PipelineError, anthropic.APIError, subscription.SubscriptionError) as exc:
            print(f"Remake failed at {', '.join(batch)}: {exc}", file=sys.stderr)
            return 1
        for word in result.remade:
            row = db.get_word(conn, word)
            print(f"  {word}: {row['sound_alike']}", flush=True)
        for word, reason in result.failed.items():
            failed += 1
            print(f"  {word}: not remade ({reason})", file=sys.stderr)
        if settings.art and not args.no_pictures and result.remade:
            # A cartoon that fails here is not lost: the card has no picture now, so the
            # next daily run draws it. Keep going with the other cards.
            if _draw(conn, client, settings, today, day=None, words=result.remade):
                failed += 1
    return 1 if failed else 0


def _client(settings: Settings):
    """The Messages API client, needed only with POLISH_BACKEND=api."""
    if settings.polish_backend != "api":
        return None  # the plan path starts Claude Code instead
    import anthropic

    # Reads ANTHROPIC_API_KEY from the environment. The SDK retries rate limits and
    # server errors by itself (twice by default), so there is no retry loop here.
    return anthropic.Anthropic()


def _draw(
    conn: sqlite3.Connection,
    client,
    settings: Settings,
    today: date,
    day: date | None,
    words: list[str] | None = None,
) -> int:
    import anthropic

    try:
        if words:
            pictures = art.redraw(conn, client, settings, words, today)
        else:
            pictures = art.draw_missing(conn, client, settings, today, day=day)
    except costs.BudgetExceeded as exc:
        print(f"Pictures paused: {exc}")
        return 0
    except (anthropic.APIError, subscription.SubscriptionError) as exc:
        print(f"Pictures failed: {exc}", file=sys.stderr)
        return 1
    if pictures.drawn:
        print(f"Drew {len(pictures.drawn)} picture(s), about ${pictures.cost_usd:.4f}.")
    for word, reason in pictures.failed.items():
        print(f"No picture for {word}: {reason}", file=sys.stderr)
    if not pictures.drawn and not pictures.failed:
        print("Every card already has a picture.")
    return 1 if pictures.failed and not pictures.drawn else 0


def cmd_polish_draw(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    return _draw(conn, _client(settings), settings, date.today(), day=args.date, words=args.word)


def cmd_polish_today(
    conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace
) -> int:
    today = args.date or date.today()
    cards = db.cards_for_day(conn, today)
    due = review.due_words(conn, today)
    print(f"New words for {today} ({len(cards)}):")
    for row in cards:
        _print_card(row)
    if not cards:
        print("  none yet: run `companion polish run`")
    print(f"\nTo review ({len(due)}):")
    for row in due:
        print(f"  {row['polish']}  =  {row['translation']}")
    return 0


def cmd_polish_mark(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    try:
        due = review.mark_word(conn, args.word, args.mark, args.date or date.today())
    except LookupError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{args.word}: {args.mark}, next review {due}")
    return 0


def cmd_polish_words_per_day(
    conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace
) -> int:
    if args.count is not None:
        try:
            db.set_words_per_day(conn, args.count)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
    print(f"Words per day: {db.get_words_per_day(conn)}")
    return 0


def cmd_polish_level(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    if args.level is not None:
        try:
            db.set_level(conn, args.level)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
    level = db.get_level(conn)
    print(f"Level: {level} ({db.LEVELS[level]})")
    return 0


def cmd_polish_import_known(
    conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace
) -> int:
    words = Path(args.file).read_text(encoding="utf-8").splitlines()
    added = db.import_known_words(conn, words, date.today())
    print(f"Imported {added} new words ({len(db.known_words(conn))} known in total).")
    return 0


def _print_recording(done: voice.Recording) -> None:
    seconds = f"{done.seconds:.1f} s" if done.seconds is not None else "? s"
    plain = ", plain script" if done.script_by == "plain" else ""
    if not done.keywords:
        cut = ", story only"
    elif done.clips:
        cut = f", {done.keywords} keyword{'' if done.keywords == 1 else 's'} + word"
    else:
        cut = ", keywords not cut"
    print(
        f"  {done.item.kind} {done.item.item_id} ({done.item.label}): {seconds}, {done.tags} tag(s){plain}{cut}",
        flush=True,
    )


def cmd_voice_record(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    if not settings.voice:
        print("The natural voice is off (VOICE=off).", file=sys.stderr)
        return 1
    if not gemini.api_key():
        print(gemini.NO_KEY, file=sys.stderr)
        return 1
    if args.limit is not None and args.limit < 1:
        print("--limit must be 1 or more", file=sys.stderr)
        return 2
    missing = 0
    if args.again:
        items = []
        for item_id in args.again:
            kind = args.kind or ("word" if item_id.isdigit() else "grammar")
            item = voice.load_item(conn, kind, item_id)
            if item is None:
                print(f"No {kind} story '{item_id}'.", file=sys.stderr)
                missing += 1
            else:
                items.append(item)
    else:
        items = voice.waiting(conn, settings, kind=args.kind)
        if not items:
            print("Every story already has a fresh recording.")
            return 0
    result = voice.record_many(
        conn, settings, items, date.today(), client=_client(settings), limit=args.limit,
        again=bool(args.again), progress=_print_recording,
    )
    for label, reason in result.failed.items():
        print(f"  {label}: not recorded ({reason})", file=sys.stderr)
    print(f"Recorded {len(result.recorded)} story(ies).")
    if result.stopped:
        print(("Paused: " if result.limited else "Stopped: ") + result.stopped, file=sys.stderr)
        return 0 if result.limited else 1
    return 1 if missing or (result.failed and not result.recorded) else 0


CHECK_TEXT = "Ciao! <gasp> Questa è una prova. <laugh>"


def cmd_voice_check(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    key = gemini.api_key()
    print(f"Key present: {'yes' if key else 'no'}")  # never the key itself
    print(f"VOICE: {'on' if settings.voice else 'off'}")
    if not key:
        print("Put GEMINI_API_KEY=... in .env (see the README) and run this again.", file=sys.stderr)
        return 1
    segments = [{"text": voice_script.collapse(voice_script.remove_unknown_tags(args.text)),
                 "style": voice_script.PLAIN_STYLE}]
    try:
        voice_id = gemini.resolve_voice(
            settings.voice_name, key, fallback=settings.voice_fallback_name, conn=conn
        )
        print(f"Voice: {settings.voice_name} -> {voice_id}")
        audio = gemini.synthesize(
            segments, voice=voice_id, model=settings.voice_model, fmt=settings.voice_format, key=key
        )
    except gemini.VoiceError as exc:
        if isinstance(exc, gemini.VoiceDailyLimit):
            voice.note_google_limit(conn, exc.retry_after)
        print(f"Check failed: {exc}", file=sys.stderr)
        return 1
    voice.count_one(conn, date.today())
    seen = gemini.accepted()
    print(f"Request form: generation_config.{seen['field']}")
    refused = " (the server refused MP3)" if seen["mp3_refused"] else ""
    print(f"Format: {audio.mime}{refused}")
    path = settings.data_dir / "tmp" / f"voice-check.{audio.extension}"
    voice.write_atomic(path, audio.data)
    seconds = f"{audio.seconds:.2f} s" if audio.seconds is not None else "unknown length"
    print(f"Recorded {seconds}: {path}")
    return 0


def cmd_voice_status(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    state = "on" if voice.active(settings) else (
        "off (VOICE=off)" if not settings.voice else "off (no GEMINI_API_KEY)"
    )
    counts = voice.summary(conn, settings, date.today())
    print(f"Natural voice: {state}")
    print(f"Recorded: {counts['recorded']}   waiting: {counts['waiting']}   failed: {counts['failed']}")
    print(f"Keywords not cut (the cartoon uses the device voice): {counts['without_clips']}")
    print(f"Today: {counts['today']} of {counts['max_per_day']} recordings")
    if counts["limit"]:
        print(counts["limit"])
    return 0


def cmd_costs(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    rows = costs.daily_totals(conn, args.days)
    print(f"Daily cap on the API key: ${settings.daily_budget_usd:.2f} (Claude plan requests are not capped)")
    if not rows:
        print("No requests logged yet.")
    for row in rows:
        line = (
            f"  {row['day']}  API ${row['cost_usd']:.4f}  {row['calls']} calls  "
            f"{row['input_tokens']} in / {row['output_tokens']} out"
        )
        if row["plan_calls"]:
            line += (
                f"  |  plan: {row['plan_calls']} calls, "
                f"${row['plan_cost_usd']:.2f} if it had been the API"
            )
        print(line)
    return 0


def cmd_serve(conn: sqlite3.Connection, settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from .web import create_app

    try:
        app = create_app(settings)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    conn.close()  # the web app opens its own connection
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="companion", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true", help="log each tool call")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database").set_defaults(func=cmd_init)

    sub.add_parser(
        "serve", help="run the web service for the study companion extension"
    ).set_defaults(func=cmd_serve)

    p_costs = sub.add_parser("costs", help="show logged API spend per day")
    p_costs.add_argument("--days", type=int, default=7)
    p_costs.set_defaults(func=cmd_costs)

    polish = sub.add_parser("polish", help="daily Polish vocabulary").add_subparsers(
        dest="polish_command", required=True
    )
    day_arg = {"type": date.fromisoformat, "metavar": "YYYY-MM-DD", "help": "default: today"}

    p_run = polish.add_parser("run", help="generate today's words (what the daily timer runs)")
    p_run.add_argument("--extra", type=int, metavar="N", help="add N more words on top of today's")
    p_run.add_argument("--date", **day_arg)
    p_run.add_argument("--no-pictures", action="store_true", help="skip drawing the pictures")
    p_run.set_defaults(func=cmd_polish_run)

    p_draw = polish.add_parser("draw", help="draw pictures for cards that have none")
    p_draw.add_argument(
        "--date", type=date.fromisoformat, metavar="YYYY-MM-DD", help="only this day (default: all)"
    )
    p_draw.add_argument(
        "--word",
        action="append",
        metavar="WORD",
        help="draw this word again even if it has a picture (repeat for more words)",
    )
    p_draw.set_defaults(func=cmd_polish_draw)

    p_today = polish.add_parser("today", help="show today's words and the words due for review")
    p_today.add_argument("--date", **day_arg)
    p_today.set_defaults(func=cmd_polish_today)

    p_mark = polish.add_parser("mark", help="record how well you remembered a word")
    p_mark.add_argument("word")
    p_mark.add_argument("mark", choices=review.MARKS)
    p_mark.add_argument("--date", **day_arg)
    p_mark.set_defaults(func=cmd_polish_mark)

    p_wpd = polish.add_parser("words-per-day", help="show or set how many new words a day")
    p_wpd.add_argument("count", type=int, nargs="?")
    p_wpd.set_defaults(func=cmd_polish_words_per_day)

    p_level = polish.add_parser("level", help="show or set your level: A1, A2, B1, B2 or C1")
    p_level.add_argument("level", nargs="?")
    p_level.set_defaults(func=cmd_polish_level)

    p_import = polish.add_parser(
        "import-known", help="load words you already know from a text file, one per line"
    )
    p_import.add_argument("file")
    p_import.set_defaults(func=cmd_polish_import_known)

    p_pool = polish.add_parser("pool", help="show the words waiting in the pool, by level")
    p_pool.add_argument("--next", type=int, default=10, metavar="N", help="show the next N words")
    p_pool.set_defaults(func=cmd_polish_pool)

    p_remake = polish.add_parser(
        "remake", help="write cards again with a keyword chain (default: every card without one)"
    )
    p_remake.add_argument("--word", action="append", metavar="WORD", help="remake this card (repeatable)")
    p_remake.add_argument("--batch", type=int, default=4, metavar="N", help="cards per request")
    p_remake.add_argument("--no-pictures", action="store_true", help="do not draw the new cartoons")
    p_remake.set_defaults(func=cmd_polish_remake)

    grammar_cmd = sub.add_parser("grammar", help="the grammar lessons").add_subparsers(
        dest="grammar_command", required=True
    )
    g_list = grammar_cmd.add_parser("list", help="sections, lessons and how many have a cartoon")
    g_list.add_argument("--lessons", action="store_true", help="list every lesson")
    g_list.set_defaults(func=cmd_grammar_list)
    g_draw = grammar_cmd.add_parser("draw", help="draw the cartoons of lessons that have none")
    g_draw.add_argument("--section", metavar="ID", help="only this section (not used with --lesson)")
    g_draw.add_argument("--lesson", action="append", metavar="ID", help="draw this lesson again (repeatable)")
    g_draw.add_argument("--limit", type=int, metavar="N", help="at most N cartoons")
    g_draw.set_defaults(func=cmd_grammar_draw)

    voice_cmd = sub.add_parser("voice", help="the natural voice that reads the stories").add_subparsers(
        dest="voice_command", required=True
    )
    v_record = voice_cmd.add_parser("record", help="record the stories that have no fresh recording")
    v_record.add_argument("--limit", type=int, metavar="N", help="at most N recordings")
    v_record.add_argument("--kind", choices=voice.KINDS, help="only word cards or only grammar lessons")
    v_record.add_argument(
        "--again", action="append", metavar="ID",
        help="record this word id or lesson id again, even if it has a recording (repeatable)",
    )
    v_record.set_defaults(func=cmd_voice_record)
    v_check = voice_cmd.add_parser("check", help="check the key and the voice with one short test")
    v_check.add_argument("--text", default=CHECK_TEXT, help=f"what to say (default: {CHECK_TEXT})")
    v_check.set_defaults(func=cmd_voice_check)
    voice_cmd.add_parser("status", help="how many stories are recorded, waiting or failed").set_defaults(
        func=cmd_voice_status
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_env_file()
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    extra = getattr(args, "extra", None)
    if extra is not None and not 1 <= extra <= db.MAX_WORDS_PER_DAY:
        print(f"--extra must be between 1 and {db.MAX_WORDS_PER_DAY}", file=sys.stderr)
        return 2
    conn = db.connect(settings.db_path)
    try:
        return args.func(conn, settings, args)
    finally:
        conn.close()  # closing twice is harmless


if __name__ == "__main__":
    sys.exit(main())
