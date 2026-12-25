import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class BrainConfig:
    name: str
    base_url: str
    model: str
    timeout_seconds: float = 60

    def __post_init__(self):
        host = urlsplit(self.base_url).hostname
        if host == "localhost":
            raise ConfigError(
                f"Brain '{self.name}': use 127.0.0.1, not localhost "
                "(localhost adds about 2 s per request on this PC)."
            )
        if host != "127.0.0.1":
            # Remote brains arrive with the authenticated API in the hosting batch (B8).
            raise ConfigError(f"Brain '{self.name}': only 127.0.0.1 is allowed, got {host!r}.")


@dataclass(frozen=True)
class Config:
    brains: tuple[BrainConfig, ...]
    timezone: str = "Asia/Calcutta"
    database: Path = ROOT / "data" / "mira.db"
    persona_file: Path = ROOT / "prompts" / "persona_v5.txt"
    context_tokens: int = 4096
    reply_tokens: int = 700
    recent_tokens: int = 1200
    reminder_check_seconds: int = 10
    manage_model: bool = True          # load the model on demand through LM Studio
    idle_minutes: int = 15
    close_lmstudio: bool = True        # after idling, close LM Studio if Mira was the one who opened it
    min_free_vram_mb: int = 3500       # the model used about 3 GB in the December tests
    min_free_ram_mb: int = 1500
    nag_minutes: int = 0
    nag_max: int = 3
    extra: dict = field(default_factory=dict)

    def persona(self) -> tuple[str, str]:
        """(text, file name used)."""
        for path in (self.persona_file, ROOT / "prompts" / "persona_v2.txt"):
            if path.is_file():
                return path.read_text(encoding="utf-8").strip(), path.name
        raise ConfigError("No persona file found in prompts/.")


def read_secret(name, env="", root=None):
    """One value from secrets.toml, else the environment variable. '' if unset or still the example text."""
    path = (root or ROOT) / "secrets.toml"
    value = os.environ.get(env, "") if env else ""
    if path.is_file():
        try:
            with open(path, "rb") as f:
                value = tomllib.load(f).get(name, "") or value
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            # The parser's own message could quote a line, and so a key.
            raise ConfigError("secrets.toml can't be read. Each line must look like: name = \"value\"") from None
    value = str(value).strip()
    return "" if value.endswith("...") else value


def load_config(path: Path | None = None) -> Config:
    path = path or ROOT / "config.toml"
    if not path.is_file():
        raise ConfigError(f"{path} not found. Copy config.example.toml to config.toml.")
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    brains = tuple(BrainConfig(**b) for b in raw.pop("brains", []))
    if not brains:
        raise ConfigError("config.toml needs at least one [[brains]] block.")
    for key in ("database", "persona_file"):
        if key in raw:
            raw[key] = ROOT / raw[key]
    try:
        return Config(brains=brains, **raw)
    except TypeError as e:
        raise ConfigError(f"Unknown setting in config.toml: {e}") from None
