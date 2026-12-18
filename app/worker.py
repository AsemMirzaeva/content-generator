"""Takes jobs from the Redis queue: makes new posts, or edits the last one."""

import asyncio
import logging
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app import captions, conversation, image_gen, jobs, memory, video_gen
from app.config import Config
from app.presets import PRESETS, Preset

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
VIDEO_YES = "video:yes:"  # + the photo's file name (without .png), so an old button animates its own photo
VIDEO_NO = "video:no"
VIDEO_OFFER = ("🎬 Turn this photo into a short video? The photo comes to life (3-5 seconds). "
               "I'll ask a couple of quick questions about how it should move.")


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


async def _offer_video(bot: Bot, redis: Redis, chat_id: int, image: Path) -> None:
    """Only for video formats (Reels, Shorts): the photo comes first, then this question with two buttons."""
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎬 Yes, make a video", callback_data=f"{VIDEO_YES}{image.stem}"[:64]),
        InlineKeyboardButton(text="No, thanks", callback_data=VIDEO_NO),
    ]])
    await bot.send_message(chat_id, VIDEO_OFFER, reply_markup=keyboard)
    # If the user types an answer ("yes") instead of tapping, the assistant needs to know what was asked.
    # Only when no new conversation has started meanwhile.
    if not await conversation.get_history(redis, chat_id):
        await conversation.save_history(redis, chat_id, [{"role": "model", "text": VIDEO_OFFER, "action": "chat"}])


def motion_prompt(post: dict | None, image: Path) -> str:
    """How the photo should move: the assistant's description if it's for this photo, else a general one."""
    if post and Path(post.get("image_path", "")).stem == image.stem:
        if post.get("video_prompt"):
            return post["video_prompt"]
        if post.get("image_prompt"):
            return f"{post['image_prompt'].split(' | edited:')[0][:400]}. The scene gently comes to life"
    return "The scene gently comes to life with subtle natural motion and a slow camera push-in"


async def make_video(bot: Bot, redis: Redis, cfg: Config, job: dict, preset: Preset) -> None:
    chat_id, image = job["chat_id"], Path(job["image_path"])
    await _status(bot, job, f"🎬 {preset.label}: bringing your photo to life (usually about 1 min)…")
    path, ai = await asyncio.to_thread(video_gen.animate, cfg, image, job["motion"], preset.resolution,
                                       job.get("seconds", video_gen.SECONDS))
    note = "" if ai else " · simple zoom (the AI video generator is busy, try again later for real motion)"
    w, h = video_gen.size(preset.resolution)
    await bot.send_video(chat_id, FSInputFile(path), caption=f"{preset.label} · video{note}",
                         width=int(w), height=int(h), supports_streaming=True)
    await _status(bot, job, f"✅ {preset.label}: your video is ready. Tell me what to change, or a new idea.")
    last = await memory.get_last(redis, chat_id)
    if last and Path(last.get("image_path", "")).stem == image.stem:
        await memory.save_last(redis, chat_id, {**last, "video_path": str(path)})


async def new_post(bot: Bot, redis: Redis, cfg: Config, job: dict, preset: Preset) -> None:
    chat_id = job["chat_id"]
    plan = None
    ready = job.get("plan") or {}
    if ready.get("image_prompt"):  # the assistant already wrote the image prompt and caption
        plan = captions.PostPlan(ready["image_prompt"], ready.get("caption", ""), ready.get("hashtags", []))
    else:
        await _status(bot, job, f"✍️ {preset.label}: writing the image prompt and caption…")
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
    await bot.send_message(chat_id, caption or "The caption couldn't be written: the AI isn't available.")
    await _status(bot, job, f"✅ {preset.label}: done. Tell me what to change, and I'll edit this version.")

    await memory.save_last(redis, chat_id, {
        "idea": job["idea"], "brief": job.get("brief", []), "preset": preset.key, "image_prompt": image_prompt,
        "caption": caption, "image_path": str(path), "video_prompt": (job.get("plan") or {}).get("video_prompt", ""),
    })
    if preset.video:
        await _offer_video(bot, redis, chat_id, path)


async def edit_post(bot: Bot, redis: Redis, cfg: Config, job: dict, preset: Preset) -> None:
    chat_id, base, change = job["chat_id"], job["base"], job["change"]
    target = job.get("target", "photo")
    image_path = Path(base.get("image_path", ""))
    caption = base.get("caption", "")

    if target in ("photo", "both"):
        if not base.get("image_path") or not image_path.exists():
            raise EditImpossible
        await _status(bot, job, f"🎨 {preset.label}: editing your photo ({change}). Usually 30–90 s…")
        image_path, remade = await asyncio.to_thread(image_gen.edit, cfg, image_path, change, preset.resolution,
                                                     preset.key, base.get("image_prompt", ""))
        note = ("remade with your change (the backup generator can't edit, so the rest may differ)"
                if remade else "edited")
        await _send_photo(bot, chat_id, image_path, f"{preset.label} · {preset.size} · {note}")

    if target in ("caption", "both") and (caption or job.get("new_caption")):
        if job.get("new_caption"):  # the assistant already rewrote it
            caption = job["new_caption"]
        else:
            await _status(bot, job, f"✍️ {preset.label}: editing the caption ({change})…")
            caption = await captions.revise_caption(cfg, base, change, preset)
        await bot.send_message(chat_id, caption)

    await _status(bot, job, f"✅ {preset.label}: edited. Tell me another change, or a new idea.")
    photo_changed = target != "caption"
    post = {
        **base,
        "image_prompt": f"{base['image_prompt']} | edited: {change}" if photo_changed else base["image_prompt"],
        "caption": caption,
        "image_path": str(image_path),
    }
    if photo_changed:
        post.pop("video_path", None)  # the old video shows the old photo
    await memory.save_last(redis, chat_id, post)
    if photo_changed and preset.video:
        await _offer_video(bot, redis, chat_id, image_path)


async def process(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    preset = PRESETS[job["preset"]]
    if job.get("video"):
        await make_video(bot, redis, cfg, job, preset)
    elif job.get("base") and job.get("change"):
        await edit_post(bot, redis, cfg, job, preset)
    else:
        await new_post(bot, redis, cfg, job, preset)


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, EditImpossible):
        return ("I can't edit that photo: it was made before editing was added. "
                "Send a new idea, and you'll be able to edit the next one.")
    text = str(exc).lower()
    if "cloudflare" in text:
        if "429" in text or "4006" in text or "allocation" in text or "limit" in text:
            return "Both free image generators are used up for today. Try again tomorrow."
        return "The image generators aren't working right now. Please try again in a few minutes."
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
