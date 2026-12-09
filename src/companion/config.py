"""Settings, read from environment variables.

On the mini PC the variables come from the `.env` file (systemd `EnvironmentFile=` or
Docker `env_file:`). For runs by hand, `load_env_file()` reads the same file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
# How the Polish job reaches Claude: "subscription" = Claude Code signed in to your Claude
# plan (CLAUDE_CODE_OAUTH_TOKEN); "api" = the Messages API, billed to ANTHROPIC_API_KEY.
POLISH_BACKENDS = ("subscription", "api")
# Who writes the keywords of the mind map made from the marks: "ai" = the study model, in a
# short request of its own; "off" = the first words of each heading and passage.
MAP_LABELS = ("ai", "off")
# The stories read aloud by Google's Gemini voice (voice/): the audio file asked for, and
# who writes the hidden voice script ("ai" = Claude, like the Polish job; "plain" = the
# story as it is, in one lively voice).
VOICE_FORMATS = ("wav", "mp3")
VOICE_SCRIPTS = ("ai", "plain")


def load_env_file(path: str | os.PathLike[str] | None = None) -> None:
    """Load KEY=VALUE lines from a .env file without overriding variables already set."""
    env_path = Path(path or os.environ.get("COMPANION_ENV_FILE", ".env"))
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    daily_budget_usd: float
    polish_model: str
    polish_effort: str
    translation_language: str
    mnemonic_languages: str
    learner_note: str
    fallbacks: bool
    polish_backend: str = "subscription"
    # Same choice for the study companion (Agent SDK): "subscription" or "api".
    study_backend: str = "subscription"
    art: bool = True
    art_model: str = "claude-opus-5-5"
    art_effort: str = "medium"
    study_model: str = "claude-opus-5-5"
    study_effort: str = "medium"
    study_language: str = ""
    # The mind map made from the marks: who writes its keywords, and with which model (empty
    # = the model chosen for the study sessions) and effort.
    study_map_labels: str = "ai"
    study_map_model: str = ""
    study_map_effort: str = "low"
    host: str = "127.0.0.1"
    port: int = 8765
    access_token: str = ""
    # Docker: the host address the port is published on (the container itself listens on
    # 0.0.0.0, so this is what decides who can reach the service).
    bind: str = ""
    # Allow running without a token when only the home network / Tailscale can reach it.
    open_on_home_network: bool = False
    # The extension's folder: the study page for the iPad serves its viewer, pen and PDF.js
    # from there. None: the checkout's own extension/ next to src/, if there is one.
    extension_dir: Path | None = None
    # The natural voice for the stories. It works only when this is on AND GEMINI_API_KEY
    # (or GOOGLE_API_KEY) is set; the key itself is never kept here, it is read when needed.
    voice: bool = True
    voice_model: str = "gemini-3.8-flash-tts"
    voice_name: str = "Puck"
    voice_fallback_name: str = "Puck"  # used when voice_name cannot be found
    voice_format: str = "wav"  # only when voice_keywords is off: the keywords need WAV
    voice_keywords: bool = True  # each recording begins with the cartoon's keywords and word
    voice_script: str = "ai"
    voice_script_model: str = ""  # empty: the Polish model
    voice_script_effort: str = "low"
    voice_max_per_day: int = 150  # recordings made per day, in case the key is ever paid
    voice_backfill_per_day: int = 20  # older stories the daily job records
    # The web service records today's words by itself, before their stories are opened.
    # Off unless asked for; the environment asks for it by default (VOICE_AHEAD).
    voice_ahead: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "companion.db"

    @property
    def study_dir(self) -> Path:
        """One sub-folder per study session; the agent's working directory lives here."""
        return self.data_dir / "study"

    @property
    def copies_dir(self) -> Path:
        """Saved copies of studied pages, one PDF per session (<session id>.pdf)."""
        return self.data_dir / "copies"

    @property
    def claude_config_dir(self) -> Path:
        """Where the Agent SDK keeps its session transcripts, so they survive restarts."""
        return self.data_dir / "claude"

    @classmethod
    def from_env(cls) -> "Settings":
        effort = _effort_from_env("POLISH_EFFORT")
        budget = float(os.environ.get("COMPANION_DAILY_BUDGET_USD", "2.00"))
        if budget <= 0:
            raise ValueError("COMPANION_DAILY_BUDGET_USD must be greater than 0")
        backend = os.environ.get("POLISH_BACKEND", "subscription").strip().lower() or "subscription"
        if backend not in POLISH_BACKENDS:
            raise ValueError(f"POLISH_BACKEND must be one of {POLISH_BACKENDS}, got {backend!r}")
        study_backend = os.environ.get("STUDY_BACKEND", "subscription").strip().lower() or "subscription"
        if study_backend not in POLISH_BACKENDS:
            raise ValueError(f"STUDY_BACKEND must be one of {POLISH_BACKENDS}, got {study_backend!r}")
        map_labels = os.environ.get("STUDY_MAP_LABELS", "ai").strip().lower() or "ai"
        if map_labels not in MAP_LABELS:
            raise ValueError(f"STUDY_MAP_LABELS must be one of {MAP_LABELS}, got {map_labels!r}")
        voice_format = os.environ.get("VOICE_FORMAT", "wav").strip().lower() or "wav"
        if voice_format not in VOICE_FORMATS:
            raise ValueError(f"VOICE_FORMAT must be one of {VOICE_FORMATS}, got {voice_format!r}")
        voice_script = os.environ.get("VOICE_SCRIPT", "ai").strip().lower() or "ai"
        if voice_script not in VOICE_SCRIPTS:
            raise ValueError(f"VOICE_SCRIPT must be one of {VOICE_SCRIPTS}, got {voice_script!r}")
        return cls(
            data_dir=Path(os.environ.get("COMPANION_DATA_DIR", "./data")),
            daily_budget_usd=budget,
            polish_model=os.environ.get("POLISH_MODEL", "claude-opus-5-5").strip(),
            polish_effort=effort,
            translation_language=os.environ.get("POLISH_TRANSLATION_LANGUAGE", "English").strip()
            or "English",
            mnemonic_languages=os.environ.get("POLISH_MNEMONIC_LANGUAGES", "").strip()
            or "Italian, English",
            learner_note=os.environ.get("POLISH_LEARNER_NOTE", "").strip(),
            fallbacks=os.environ.get("CLAUDE_FALLBACKS", "on").strip().lower() != "off",
            polish_backend=backend,
            study_backend=study_backend,
            art=os.environ.get("POLISH_ART", "on").strip().lower() != "off",
            art_model=os.environ.get("POLISH_ART_MODEL", "claude-opus-5-5").strip(),
            art_effort=_effort_from_env("POLISH_ART_EFFORT"),
            study_model=os.environ.get("STUDY_MODEL", "claude-fable-5-2").strip(),
            study_effort=_effort_from_env("STUDY_EFFORT", "xhigh"),
            study_language=os.environ.get("STUDY_LANGUAGE", "").strip(),
            study_map_labels=map_labels,
            study_map_model=os.environ.get("STUDY_MAP_MODEL", "").strip(),
            study_map_effort=_effort_from_env("STUDY_MAP_EFFORT", "low"),
            host=os.environ.get("COMPANION_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=int(os.environ.get("COMPANION_PORT", "8765")),
            access_token=os.environ.get("COMPANION_ACCESS_TOKEN", "").strip(),
            bind=os.environ.get("COMPANION_BIND", "").strip(),
            open_on_home_network=os.environ.get("COMPANION_NO_TOKEN_ON_HOME_NETWORK", "no")
            .strip()
            .lower()
            in ("yes", "on", "true", "1"),
            extension_dir=Path(v) if (v := os.environ.get("COMPANION_EXTENSION_DIR", "").strip()) else None,
            voice=os.environ.get("VOICE", "on").strip().lower() != "off",
            voice_model=os.environ.get("VOICE_MODEL", "").strip() or "gemini-3.8-flash-tts",
            voice_name=os.environ.get("VOICE_NAME", "").strip() or "Puck",
            voice_fallback_name=os.environ.get("VOICE_FALLBACK_NAME", "").strip() or "Puck",
            voice_format=voice_format,
            voice_keywords=os.environ.get("VOICE_KEYWORDS", "on").strip().lower() != "off",
            voice_script=voice_script,
            voice_script_model=os.environ.get("VOICE_SCRIPT_MODEL", "").strip(),
            voice_script_effort=_effort_from_env("VOICE_SCRIPT_EFFORT", "low"),
            voice_max_per_day=_count_from_env("VOICE_MAX_PER_DAY", 150),
            voice_backfill_per_day=_count_from_env("VOICE_BACKFILL_PER_DAY", 20),
            voice_ahead=os.environ.get("VOICE_AHEAD", "on").strip().lower() != "off",
        )


def _effort_from_env(name: str, default: str = "medium") -> str:
    effort = os.environ.get(name, default).strip().lower() or default
    if effort not in EFFORT_LEVELS:
        raise ValueError(f"{name} must be one of {EFFORT_LEVELS}, got {effort!r}")
    return effort


def _count_from_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from None
    if value < 0:
        raise ValueError(f"{name} must be 0 or more, got {value}")
    return value
