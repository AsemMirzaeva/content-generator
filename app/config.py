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
    gemini_api_key: str | None = None  # Google AI Studio; without it the local AI does the talking
    gemini_model: str = "gemini-3.1-flash-lite"
    # Requests the bot sends to Gemini in any 60 s; from the next one on, Ollama's cloud model answers.
    # The free tier allows 15 per minute: 12 leaves room for the occasional second (hedged) request.
    gemini_rpm_budget: int = 12
    redis_url: str = "redis://localhost:6379/0"
    # How Telegram updates reach the bot: "rabbitmq" (gateway.py puts them in RabbitMQ, main.py reads them;
    # nothing is lost while main.py restarts) or "polling" (main.py asks Telegram itself, no gateway).
    telegram_via: str = "rabbitmq"
    rabbitmq_url: str = "amqp://guest:guest@127.0.0.1:5672/"  # RabbitMQ's default local-only account
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "gemma3:4b"
    # Ollama cloud model (needs `ollama signin` on this PC). Empty = skip straight to the local model.
    ollama_cloud_model: str = ""
    image_space: str = "Tongyi-MAI/Z-Image-Turbo"
    edit_space: str = "black-forest-labs/FLUX.1-Kontext-Dev"
    video_space: str = "zerogpu-aoti/wan2-2-fp8da-aoti-faster"  # photo -> short video (Wan 2.2)
    # ComfyUI on this PC: videos are made on its GPU first. Empty = online Space only.
    comfy_url: str = "http://127.0.0.1:8188"
    # Backup image generator (Cloudflare Workers AI), used when Hugging Face fails. Optional.
    cloudflare_account_id: str | None = None
    cloudflare_api_token: str | None = None
    # Pexels (free stock photos): offers real photos as a video's start picture. Optional.
    pexels_api_key: str | None = None
    output_dir: Path = PROJECT_DIR / "outputs"
    # Telegram user IDs allowed to use the bot. Empty = anyone who finds the bot.
    allowed_user_ids: frozenset[int] = field(default_factory=frozenset)


    @property
    def cloudflare_ready(self) -> bool:
        return bool(self.cloudflare_account_id and self.cloudflare_api_token)


def load_config() -> Config:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing. Add it to the .env file.")
    cfg = Config(
        telegram_token=token,
        hf_token=os.getenv("HF_TOKEN") or None,
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", Config.gemini_model),
        gemini_rpm_budget=int(os.getenv("GEMINI_RPM_BUDGET", Config.gemini_rpm_budget)),
        redis_url=os.getenv("REDIS_URL", Config.redis_url),
        telegram_via=os.getenv("TELEGRAM_VIA", Config.telegram_via).strip().lower(),
        rabbitmq_url=os.getenv("RABBITMQ_URL", Config.rabbitmq_url),
        ollama_url=os.getenv("OLLAMA_URL", Config.ollama_url),
        ollama_model=os.getenv("OLLAMA_MODEL", Config.ollama_model),
        ollama_cloud_model=os.getenv("OLLAMA_CLOUD_MODEL", Config.ollama_cloud_model).strip(),
        image_space=os.getenv("IMAGE_SPACE", Config.image_space),
        edit_space=os.getenv("EDIT_SPACE", Config.edit_space),
        video_space=os.getenv("VIDEO_SPACE", Config.video_space),
        comfy_url=os.getenv("COMFY_URL", Config.comfy_url).strip().rstrip("/"),
        cloudflare_account_id=os.getenv("CLOUDFLARE_ACCOUNT_ID") or None,
        cloudflare_api_token=os.getenv("CLOUDFLARE_API_TOKEN") or None,
        pexels_api_key=(os.getenv("PEXELS_API_KEY") or "").strip() or None,
        allowed_user_ids=_int_set(os.getenv("ALLOWED_USER_IDS", "")),
    )
    if cfg.telegram_via not in ("rabbitmq", "polling"):
        raise SystemExit("TELEGRAM_VIA must be rabbitmq or polling.")
    cfg.output_dir.mkdir(exist_ok=True)
    return cfg
