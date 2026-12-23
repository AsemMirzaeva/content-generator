"""Takes jobs from the Redis queue: makes new posts, or edits the last one."""

import asyncio
import logging
import subprocess
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app import captions, comfy, conversation, image_gen, jobs, memory, menu, project_worker, video_gen
from app.config import Config
from app.presets import PRESETS, VIDEO_SIZES, Preset, resolution_of, size_label

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
VIDEO_YES = "video:yes:"  # + the photo's file name (without .png), so an old button animates its own photo
VIDEO_NO = "video:no"
VIDEO_OFFER = ("🎬 Turn this photo into a short video? The photo comes to life (3-5 seconds). "
               "I'll ask a couple of quick questions about how it should move.")


class EditImpossible(Exception):
    """The last photo can't be edited (e.g. it was made before edits were supported)."""


async def _status(bot: Bot, job: dict, text: str) -> None:
    if not job.get("status_message_id"):  # e.g. a storyboard clip: it reports on its own video message
        return
    try:
        await bot.edit_message_text(text, chat_id=job["chat_id"], message_id=job["status_message_id"])
    except TelegramBadRequest:
        pass  # message unchanged or deleted; status updates are best effort


def preview(path: Path) -> Path:
    """A small JPEG copy for Telegram (a PNG is ~10x bigger and slow to upload); the PNG stays for the work."""
    jpg = path.with_suffix(".preview.jpg")
    if not jpg.exists():
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(path), "-q:v", "3", str(jpg)], check=True)
    return jpg


async def _send_photo(bot: Bot, chat_id: int, path: Path, label: str) -> None:
    # Telegram compresses photos anyway; the full-quality file is sent only when the user asks for it.
    jpg = await asyncio.to_thread(preview, path)
    await bot.send_photo(chat_id, FSInputFile(jpg), caption=label)


REMAKE = "remake:"  # + a key of VIDEO_SIZES + ":" + the start of the photo's file name


def size_keyboard(language: str | None, image: Path, post: dict) -> InlineKeyboardMarkup:
    """Under the first frame: ✅ Yes, plus the other sizes (tapping one makes the photo again in that size)."""
    rows = [[InlineKeyboardButton(text=menu.text(language, "video_ok"),
                                  callback_data=f"{VIDEO_YES}{image.stem}"[:64])]]
    if not post.get("image_prompt"):  # the user's own photo can't be made again in another size
        return InlineKeyboardMarkup(inline_keyboard=rows)
    current = resolution_of(post)
    sizes = [InlineKeyboardButton(text=f"{label} · {res.split(' ')[0].replace('x', '×')}" + (" ✓" if res == current else ""),
                                  callback_data=f"{REMAKE}{key}:{image.stem}"[:64])
             for key, (label, res) in VIDEO_SIZES.items()]
    rows += [sizes[:3], sizes[3:]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _offer_video(bot: Bot, redis: Redis, chat_id: int, image: Path) -> None:
    """Only for video formats (Reels, Shorts, Telegram stories): the photo is the video's first frame.
    The user confirms it with the button (the video is made straight away), or writes what to change."""
    language = await conversation.get_language(redis, chat_id)
    last = await memory.get_last(redis, chat_id) or {}
    question = menu.text(language, "video_check", size=size_label(resolution_of(last)))
    if last.get("image_prompt"):
        question += "\n" + menu.text(language, "sizes_hint")
    await bot.send_message(chat_id, question, reply_markup=size_keyboard(language, image, last))
    # If the user types instead of tapping ("yes", or a change), the assistant needs to know what was asked.
    await conversation.save_history(redis, chat_id, [{"role": "model", "text": question, "action": "chat"}])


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
    seconds = job.get("seconds", video_gen.SECONDS)
    # On this PC's graphics card: ~3.5 min for 3 s, ~6 min for 5 s; the online Space takes about a minute.
    wait = (f"usually {3 if seconds <= 3.5 else 4} min" if comfy.available(cfg) else "usually about 1 min")
    await _status(bot, job, f"🎬 {preset.label}: bringing your photo to life ({wait})…")
    resolution = job.get("size") or preset.resolution  # the size the user chose, else the format's
    path, ai = await asyncio.to_thread(video_gen.animate, cfg, image, job["motion"], resolution, seconds)
    note = "" if ai else " · simple zoom (the AI video generator is busy, try again later for real motion)"
    w, h = video_gen.size(resolution)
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
    resolution = job.get("resolution") or preset.resolution  # a video size the user chose, else the format's
    path = await asyncio.to_thread(image_gen.generate, cfg, image_prompt, resolution, preset.key)

    await _send_photo(bot, chat_id, path, f"{preset.label} · {size_label(resolution)}")
    caption = plan.caption_text() if plan else ""
    await memory.save_last(redis, chat_id, {
        "id": path.stem, "idea": job["idea"], "brief": job.get("brief", []), "preset": preset.key,
        "image_prompt": image_prompt, "caption": caption, "image_path": str(path),
        "video_prompt": (job.get("plan") or {}).get("video_prompt", ""),
        "resolution": resolution,
    })
    # The caption carries the keyboard, so the History button shows up after the first post.
    language = await conversation.get_language(redis, chat_id)
    await bot.send_message(chat_id, caption or "The caption couldn't be written: the AI isn't available.",
                           reply_markup=menu.keyboard(language, has_history=True))
    await _status(bot, job, f"✅ {preset.label}: done. Tell me what to change, and I'll edit this version.")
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
        image_path, remade = await asyncio.to_thread(image_gen.edit, cfg, image_path, change, resolution_of(base),
                                                     preset.key, base.get("image_prompt", ""))
        note = ("remade with your change (the backup generator can't edit, so the rest may differ)"
                if remade else "edited")
        await _send_photo(bot, chat_id, image_path, f"{preset.label} · {size_label(resolution_of(base))} · {note}")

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
    if job.get("project"):  # a storyboard video: planning, a keyframe, or one clip
        await project_worker.process(bot, redis, cfg, job)
    elif job.get("video"):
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


async def run_worker(bot: Bot, redis: Redis, cfg: Config, video: bool = False, name: str = "worker") -> None:
    """One worker of a line: video=True takes videos (the graphics card), otherwise photos and edits."""
    log.info("Worker started: %s", name)
    while True:
        try:
            got = await jobs.dequeue(redis, video)
        except RedisError as exc:
            log.warning("Redis problem while waiting for jobs, retrying in 3 s: %s", exc)
            await asyncio.sleep(3)
            continue
        if got is None:
            continue
        job, raw = got
        if bool(job.get("video")) != video:  # a job from before the two lines: move it to its own line
            await jobs.requeue(redis, job)
            await jobs.done(redis, raw, video)
            continue
        try:
            await process(bot, redis, cfg, job)
        except asyncio.CancelledError:
            # The bot is stopping in the middle of this job: it stays in the "working" list, and the next
            # start puts it back in its line (jobs.recover), so a restart doesn't lose it.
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
        await jobs.done(redis, raw, video)
