"""Settings loaded from the .env file (secrets) with sensible defaults."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")


def _int_set(value: str) -> frozenset[int]:
    return frozenset(int(x) for x in value.replace(" ", "").split(",") if x)


@dataclass(frozen=True)
class Config:
    telegram_token: str
    hf_token: str | None
    redis_url: str = "redis://localhost:6379/0"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "gemma3:4b"
    image_space: str = "Tongyi-MAI/Z-Image-Turbo"
    edit_space: str = "black-forest-labs/FLUX.1-Kontext-Dev"
    output_dir: Path = PROJECT_DIR / "outputs"
    # Telegram user IDs allowed to use the bot. Empty = anyone who finds the bot.
    allowed_user_ids: frozenset[int] = field(default_factory=frozenset)


def load_config() -> Config:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing. Add it to the .env file.")
    cfg = Config(
        telegram_token=token,
        hf_token=os.getenv("HF_TOKEN") or None,
        redis_url=os.getenv("REDIS_URL", Config.redis_url),
        ollama_url=os.getenv("OLLAMA_URL", Config.ollama_url),
        ollama_model=os.getenv("OLLAMA_MODEL", Config.ollama_model),
        image_space=os.getenv("IMAGE_SPACE", Config.image_space),
        edit_space=os.getenv("EDIT_SPACE", Config.edit_space),
        allowed_user_ids=_int_set(os.getenv("ALLOWED_USER_IDS", "")),
    )
    cfg.output_dir.mkdir(exist_ok=True)
    return cfg
