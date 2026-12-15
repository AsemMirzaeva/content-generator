"""Takes jobs from the Redis queue: makes new posts, or edits the last one."""

import asyncio
import logging
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app import captions, image_gen, jobs, memory
from app.config import Config
from app.presets import PRESETS, Preset

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2


class EditImpossible(Exception):
    """The last photo can't be edited (e.g. it was made before edits were supported)."""


async def _status(bot: Bot, job: dict, text: str) -> None:
    try:
        await bot.edit_message_text(text, chat_id=job["chat_id"], message_id=job["status_message_id"])
    except TelegramBadRequest:
        pass  # message unchanged or deleted; status updates are best effort


async def _send_photo(bot: Bot, chat_id: int, path: Path, label: str) -> None:
    # Telegram compresses photos; the full-quality file is sent only when the user asks for it.
    await bot.send_photo(chat_id, FSInputFile(path), caption=label)


async def new_post(bot: Bot, redis: Redis, cfg: Config, job: dict, preset: Preset) -> None:
    chat_id = job["chat_id"]
    await _status(bot, job, f"✍️ {preset.label}: writing the image prompt and caption…")
    plan = None
    try:
        plan = await captions.plan_post(cfg, job["idea"], preset)
    except Exception as exc:  # Ollama off, model missing, bad JSON…
        log.warning("Caption step failed, using the idea as the image prompt: %s", exc)
    image_prompt = plan.image_prompt if plan else job["idea"]
    log.info("Image prompt: %s", image_prompt)

    await _status(bot, job, f"🎨 {preset.label}: generating the image (usually 20–60 s)…")
    path = await asyncio.to_thread(image_gen.generate, cfg, image_prompt, preset.resolution, preset.key)

    await _send_photo(bot, chat_id, path, f"{preset.label} · {preset.size}")
    caption = plan.caption_text() if plan else ""
    await bot.send_message(chat_id, caption or "The caption couldn't be written: the local AI (Ollama) isn't available.")
    await _status(bot, job, f"✅ {preset.label}: done. Write what to change, and I'll edit this version.")

    await memory.save_last(redis, chat_id, {
        "idea": job["idea"], "preset": preset.key, "image_prompt": image_prompt,
        "caption": caption, "image_path": str(path),
    })


async def edit_post(bot: Bot, redis: Redis, cfg: Config, job: dict, preset: Preset) -> None:
    chat_id, base, change = job["chat_id"], job["base"], job["change"]
    target = job.get("target", "photo")
    image_path = Path(base.get("image_path", ""))
    caption = base.get("caption", "")

    if target in ("photo", "both"):
        if not base.get("image_path") or not image_path.exists():
            raise EditImpossible
        await _status(bot, job, f"🎨 {preset.label}: editing your photo ({change}). Usually 30–90 s…")
        image_path = await asyncio.to_thread(image_gen.edit, cfg, image_path, change, preset.resolution, preset.key)
        await _send_photo(bot, chat_id, image_path, f"{preset.label} · {preset.size} · edited")

    if target in ("caption", "both") and caption:
        await _status(bot, job, f"✍️ {preset.label}: editing the caption ({change})…")
        caption = await captions.revise_caption(cfg, base, change, preset)
        await bot.send_message(chat_id, caption)

    await _status(bot, job, f"✅ {preset.label}: edited. Write another change, or send a new idea.")
    await memory.save_last(redis, chat_id, {
        **base,
        "image_prompt": f"{base['image_prompt']} | edited: {change}" if target != "caption" else base["image_prompt"],
        "caption": caption,
        "image_path": str(image_path),
    })


async def process(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    preset = PRESETS[job["preset"]]
    if job.get("base") and job.get("change"):
        await edit_post(bot, redis, cfg, job, preset)
    else:
        await new_post(bot, redis, cfg, job, preset)


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, EditImpossible):
        return ("I can't edit that photo: it was made before editing was added. "
                "Send a new idea, and you'll be able to edit the next one.")
    text = str(exc).lower()
    if "quota" in text or "zerogpu" in text:
        return "The free Hugging Face GPU quota is used up for now. Try again later."
    return "Something went wrong. Please try again."


async def run_worker(bot: Bot, redis: Redis, cfg: Config) -> None:
    log.info("Worker started")
    while True:
        try:
            job = await jobs.dequeue(redis)
        except RedisError as exc:
            log.warning("Redis problem while waiting for jobs, retrying in 3 s: %s", exc)
            await asyncio.sleep(3)
            continue
        if job is None:
            continue
        try:
            await process(bot, redis, cfg, job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            job["attempts"] = job.get("attempts", 0) + 1
            log.exception("Job failed (attempt %s/%s)", job["attempts"], MAX_ATTEMPTS)
            no_retry = isinstance(exc, EditImpossible) or "quota" in str(exc).lower()
            if job["attempts"] < MAX_ATTEMPTS and not no_retry:
                await _status(bot, job, "⚠️ Something failed, retrying…")
                await jobs.requeue(redis, job)
            else:
                await _status(bot, job, f"❌ {_friendly_error(exc)}")
