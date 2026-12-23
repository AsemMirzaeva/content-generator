"""The work of storyboard videos (see app/project.py), done by the bot's workers:
- "plan" (photo line): the AI splits the description into shots, and one keyframe is drawn per shot;
- "frame" (photo line): one keyframe is redrawn or edited;
- "clip" (video line, the graphics card): one clip is made from its own keyframe. After each clip the finished
  clips are joined and the video in the chat is replaced, then the next clip is queued, so other users' videos
  can go in between.
"""

import asyncio
import logging
import tempfile
import threading
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo
from redis.asyncio import Redis

from app import assistant, comfy, image_gen, jobs, project, video_gen
from app.config import Config
from app.presets import PRESETS
from app.project import t

log = logging.getLogger(__name__)

PREFIX = "pj:"  # buttons: pj:<action>:<project id>:<version>[:<number>[:<number>]]
LIVE = ("draft", "storyboard_ready", "generating", "paused", "editing", "review")
NO_TEXT = " No text, letters, logos or watermarks."


# ---- buttons -----------------------------------------------------------------------------------------------

def data(p: dict[str, Any], action: str, *numbers: int) -> str:
    return ":".join([f"{PREFIX}{action}", p["id"], str(p["ver"]), *(str(n) for n in numbers)])


def _button(p: dict[str, Any], key: str, action: str, *numbers: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=t(p, key), callback_data=data(p, action, *numbers))


def keyboard(p: dict[str, Any]) -> InlineKeyboardMarkup | None:
    """The buttons of the project's current state."""
    status = p["status"]
    if status == "storyboard_ready":
        rows = [[_button(p, "approve", "approve")],
                [_button(p, "edit_frame", "frames", 0), _button(p, "redo_frame", "frames", 1)],
                [_button(p, "cancel", "cancel")]]
    elif status == "generating":
        rows = [[_button(p, "stop", "stop")]]
    elif status == "paused":
        rows = ([[_button(p, "edit_clip", "clips", 0)]] if project.finished(p) else []) + \
               [[_button(p, "continue", "continue")], [_button(p, "cancel", "cancel")]]
    elif status == "review":
        rows = [[_button(p, "edit_clip", "clips", 0), _button(p, "redo_clip", "clips", 1)],
                [_button(p, "finish", "finish")]]
    else:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


def picker(p: dict[str, Any], action: str, numbers: list[int]) -> InlineKeyboardMarkup:
    """Number buttons (frames or clips, counted from 1), then Back."""
    buttons = [InlineKeyboardButton(text=str(i + 1), callback_data=data(p, action, i)) for i in numbers]
    rows = [buttons[k:k + 5] for k in range(0, len(buttons), 5)]
    return InlineKeyboardMarkup(inline_keyboard=rows + [[_button(p, "back", "back")]])


def versions_picker(p: dict[str, Any], i: int) -> InlineKeyboardMarkup:
    c = project.clip(p, i)
    row = [InlineKeyboardButton(text=t(p, "version", v=k + 1) + (" ✓" if k == c["current"] else ""),
                                callback_data=data(p, "use", i, k)) for k in range(len(c["versions"]))]
    rows = [row[k:k + 5] for k in range(0, len(row), 5)]
    return InlineKeyboardMarkup(inline_keyboard=rows + [[_button(p, "new_version", "new", i)],
                                                        [_button(p, "back", "back")]])


def caption(p: dict[str, Any]) -> str:
    """The text under the project's video (or on its panel before the first clip)."""
    total, count = p["seconds"], len(p["lengths"])
    done = project.finished(p)
    status = p["status"]
    if status == "generating":
        if not done:
            return t(p, "approved", minutes=project.minutes_for(p["lengths"])) + "\n\n" + \
                t(p, "making")
        return t(p, "progress", done=project.finished_seconds(p), total=total)
    if status == "paused":
        return t(p, "paused", done=project.finished_seconds(p), total=total)
    if status == "editing":
        return t(p, "clip_working", n=int(p.get("editing_index") or 0) + 1)
    if status == "review":
        return t(p, "review", count=count, total=total)
    if status == "done":
        return t(p, "done", total=total)
    if status == "cancelled":
        return t(p, "cancelled")
    return ""


def board_text(p: dict[str, Any]) -> str:
    return t(p, "board", seconds=p["seconds"], minutes=project.minutes_for(p["lengths"]))


async def refresh(bot: Bot, p: dict[str, Any], markup: InlineKeyboardMarkup | None = None,
                  text: str | None = None) -> None:
    """Update the project's panel: the video message once there is one, else the text message."""
    markup = markup if markup is not None else keyboard(p)
    text = text if text is not None else caption(p)
    try:
        if p.get("message_id"):
            await bot.edit_message_caption(chat_id=p["chat_id"], message_id=p["message_id"], caption=text,
                                           reply_markup=markup)
        elif p.get("control_id"):
            await bot.edit_message_text(text, chat_id=p["chat_id"], message_id=p["control_id"], reply_markup=markup)
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            log.warning("Couldn't update the project's message: %s", exc)


async def show_video(bot: Bot, redis: Redis, p: dict[str, Any], video: Path) -> None:
    """Put the joined video in the chat: replace the one already there (editMessageMedia), or, if that fails,
    send the new one first and then delete the old one."""
    w, h = (int(x) for x in video_gen.size(p["resolution"]))
    media = InputMediaVideo(media=FSInputFile(video), caption=caption(p), width=w, height=h, supports_streaming=True)
    if p.get("message_id"):
        try:
            await bot.edit_message_media(media=media, chat_id=p["chat_id"], message_id=p["message_id"],
                                         reply_markup=keyboard(p))
            return
        except TelegramBadRequest as exc:
            log.warning("Couldn't replace the video in place, sending a new one: %s", exc)
    sent = await bot.send_video(p["chat_id"], FSInputFile(video), caption=caption(p), width=w, height=h,
                                supports_streaming=True, reply_markup=keyboard(p))
    old_video, panel = p.get("message_id"), p.get("control_id")
    await project.save(redis, p["id"], message_id=sent.message_id)
    p["message_id"] = sent.message_id
    if old_video:
        try:
            await bot.delete_message(p["chat_id"], old_video)
        except TelegramBadRequest:
            pass
    elif panel:  # the first clip: the text panel above loses its buttons, the video has them now
        try:
            await bot.edit_message_reply_markup(chat_id=p["chat_id"], message_id=panel, reply_markup=None)
        except TelegramBadRequest:
            pass


async def _status(bot: Bot, job: dict, text: str) -> None:
    try:
        await bot.edit_message_text(text, chat_id=job["chat_id"], message_id=job["status_message_id"])
    except TelegramBadRequest:
        pass


async def _delete(bot: Bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.delete_message(chat_id, message_id)
    except TelegramBadRequest:
        pass


# ---- storyboard --------------------------------------------------------------------------------------------

KEEP_ALL = " Keep everything else exactly the same."
KEEP_SUBJECT = (" It must stay exactly the same individual: {look} Do not replace it with another animal, person or "
                "object, do not change its colors, markings, age or size. Keep the same place, lighting and style.")
RESTYLE = "Redraw this photo in this style: {style}. Keep the same subject, its pose, the place and the composition."


def _draw_local(cfg: Config, p: dict[str, Any], i: int, prompt: str, change: str, base: Path | None,
                dest: Path, keep: str) -> None:
    """On this PC's graphics card: Z-Image Turbo (about 15 s a frame) or, for a change, FLUX.1 Kontext (about 1 min).
    ComfyUI runs one workflow at a time, so a frame waits if a video is being made."""
    w, h = (int(x) for x in video_gen.size(p["resolution"]))
    with tempfile.TemporaryDirectory() as tmp:
        if change and base:
            name = comfy.upload(cfg, base)
            workflow = comfy.photo_edit(name, f"{change.rstrip('.')}.{keep}", f"{p['id']}_kf{i + 1}")
        else:
            workflow = comfy.photo(prompt + NO_TEXT, w, h, f"{p['id']}_kf{i + 1}")
        src = comfy.run(cfg, workflow, Path(tmp), timeout=600)[0]
        image_gen._fit_png(src, dest, f"{w}x{h}")


async def _draw(cfg: Config, p: dict[str, Any], i: int, prompt: str, change: str = "", base: Path | None = None,
                keep: str = KEEP_ALL) -> Path:
    """One keyframe, saved as keyframeNN_vK.png in the project's folder: a new picture from `prompt`, or, with
    `change` and `base`, an edit of base. On the graphics card first (no daily limit), else online."""
    dest = project.next_name(cfg, p["id"], "keyframe", i, ".png")
    if comfy.available(cfg):
        try:
            await asyncio.to_thread(_draw_local, cfg, p, i, prompt, change, base, dest, keep)
            return dest
        except Exception as exc:
            log.warning("Frame on the graphics card failed, using the online service: %r", exc)
    if change and base:
        path, _remade = await asyncio.to_thread(image_gen.edit, cfg, base, change, p["resolution"],
                                                f"{p['id']}_kf", prompt)
    else:
        path = await asyncio.to_thread(image_gen.generate, cfg, prompt + NO_TEXT, p["resolution"], f"{p['id']}_kf")
    path.replace(dest)
    return dest


async def _first_frame(cfg: Config, p: dict[str, Any], prompt: str) -> Path:
    """Shot 1: the user's photo (redrawn in the chosen style, unless they chose "like my photo"), else a new picture."""
    given = Path(p.get("first_frame") or "")
    if p.get("first_frame") and given.exists():
        if p.get("style") and p["style"] != project.STYLES["photo"][0]:
            return await _draw(cfg, p, 0, prompt, RESTYLE.format(style=p["style"]), given, keep="")
        dest = project.next_name(cfg, p["id"], "keyframe", 0, ".png")
        await asyncio.to_thread(image_gen._fit_png, given, dest, p["resolution"].split(" ")[0])
        return dest
    return await _draw(cfg, p, 0, prompt)


async def _later_frame(cfg: Config, p: dict[str, Any], i: int, shot: dict, first: Path) -> Path:
    """Shots 2+: shot 1's frame edited (new pose or framing), so it's the same subject, place and style."""
    if shot.get("edit"):
        keep = KEEP_SUBJECT.format(look=(p.get("look") or p.get("photo") or "the subject in the photo.").strip())
        return await _draw(cfg, p, i, shot["image"], shot["edit"], first, keep=keep)
    return await _draw(cfg, p, i, shot["image"])


async def plan(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    from app.worker import preview  # the worker imports this module
    p = await project.get(redis, job["project"])
    if not p or p["status"] != "draft":
        return
    await _status(bot, job, t(p, "planning"))
    preset = PRESETS[p["preset"]]
    try:
        board = await assistant.storyboard(cfg, p["idea"], preset.label, p["resolution"], p["lengths"],
                                           p["language"] or "English", p.get("photo", ""), p.get("style", ""))
    except Exception as exc:
        log.warning("Couldn't plan the storyboard: %r", exc)
        await project.bump(redis, p["id"], awaiting="describe")
        await _status(bot, job, t(p, "no_plan"))
        return
    log.info("Storyboard %s: %s", p["id"], board)
    look = board["look"]
    shots = [{"image": f"{s['image']}. {look}".strip(". "), "motion": s["motion"], "edit": s.get("edit", ""),
              "keyframes": [], "current": 0} for s in board["shots"]]
    count = len(shots)
    await project.save(redis, p["id"], look=look)
    p["look"] = look
    await _status(bot, job, t(p, "drawing", done=0, count=count))
    first = await _first_frame(cfg, p, shots[0]["image"])
    shots[0]["keyframes"] = [str(first)]
    for i in range(1, count):  # one after another: each is made from frame 1
        await _status(bot, job, t(p, "drawing", done=i, count=count))
        shots[i]["keyframes"] = [str(await _later_frame(cfg, p, i, shots[i], first))]
    await project.save(redis, p["id"], shots=shots, caption=board["caption"])

    previews = [await asyncio.to_thread(preview, Path(s["keyframes"][0])) for s in shots]
    if count == 1:
        await bot.send_photo(p["chat_id"], FSInputFile(previews[0]), caption="1")
    else:
        await bot.send_media_group(p["chat_id"], [
            InputMediaPhoto(media=FSInputFile(jpg), caption=str(i + 1))
            for i, jpg in enumerate(previews)])
    await _delete(bot, p["chat_id"], job["status_message_id"])
    p = await project.bump(redis, p["id"], status="storyboard_ready")
    sent = await bot.send_message(p["chat_id"], board_text(p), reply_markup=keyboard(p))
    await project.save(redis, p["id"], control_id=sent.message_id)


async def frame(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    """Redraw (no change) or edit (with the user's change) one keyframe, then show the storyboard's buttons again."""
    from app.worker import preview
    p = await project.get(redis, job["project"])
    if not p or p["status"] != "storyboard_ready":
        return
    i, change = job["index"], job.get("change", "")
    shot = p["shots"][i]
    await _status(bot, job, t(p, "frame_working", n=i + 1))
    try:
        if change:  # the user's change, on this frame
            path = await _draw(cfg, p, i, shot["image"], change, project.keyframe(p, i))
        elif i == 0:  # drawn again the way it was made
            path = await _first_frame(cfg, p, shot["image"])
        else:
            path = await _later_frame(cfg, p, i, shot, project.keyframe(p, 0))
    except Exception as exc:  # the old frame stays; the storyboard's buttons come back below
        log.warning("Couldn't redraw frame %s of project %s: %r", i + 1, p["id"], exc)
        await _status(bot, job, "⚠️ " + t(p, "frame_failed", n=i + 1))
    else:
        p = await project.get(redis, p["id"])
        shots = p["shots"]
        shots[i]["keyframes"].append(str(path))
        shots[i]["current"] = len(shots[i]["keyframes"]) - 1
        if change:
            shots[i]["image"] = f"{shots[i]['image']} Changed: {change}"
        await project.save(redis, p["id"], shots=shots)
        await bot.send_photo(p["chat_id"], FSInputFile(await asyncio.to_thread(preview, path)),
                             caption=t(p, "frame_done", n=i + 1))
        await _delete(bot, p["chat_id"], job["status_message_id"])
    if p.get("control_id"):  # the old panel loses its buttons; a new one comes under the new frame
        try:
            await bot.edit_message_reply_markup(chat_id=p["chat_id"], message_id=p["control_id"], reply_markup=None)
        except TelegramBadRequest:
            pass
    p = await project.bump(redis, p["id"])
    sent = await bot.send_message(p["chat_id"], board_text(p), reply_markup=keyboard(p))
    await project.save(redis, p["id"], control_id=sent.message_id)


# ---- clips -------------------------------------------------------------------------------------------------

def clip_job(p: dict[str, Any], i: int, mode: str = "gen", motion: str = "", image_change: str = "") -> dict:
    return {"video": True, "project": p["id"], "step": "clip", "chat_id": p["chat_id"], "preset": p["preset"],
            "index": i, "run": p["run"], "mode": mode, "motion": motion, "image_change": image_change}


async def make_clip(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    """One clip on the graphics card. Stop (a new "run", or another state) interrupts it between denoising
    steps; it's checked again before the clip is saved."""
    p = await project.get(redis, job["project"])
    expected = "generating" if job["mode"] == "gen" else "editing"
    if not p or p["run"] != job["run"] or p["status"] != expected:
        log.info("Dropped an outdated clip job of project %s", job["project"])
        return
    i, run = job["index"], job["run"]
    try:
        if job.get("image_change"):  # the change needs a different first frame: edit the keyframe first
            path = await _draw(cfg, p, i, p["shots"][i]["image"], job["image_change"], project.keyframe(p, i))
            shots = p["shots"]
            shots[i]["keyframes"].append(str(path))
            shots[i]["current"] = len(shots[i]["keyframes"]) - 1
            shots[i]["image"] = f"{shots[i]['image']} Changed: {job['image_change']}"
            await project.save(redis, p["id"], shots=shots)
            p = await project.get(redis, p["id"])
        motion = job.get("motion") or (project.clip(p, i) or {}).get("motion") or p["shots"][i]["motion"]
        dest = project.next_name(cfg, p["id"], "clip", i, ".mp4")
        stop = threading.Event()

        async def watch() -> None:  # the clip is made in a thread; this tells it when the user pressed Stop
            while not stop.is_set():
                await asyncio.sleep(1)
                now = await project.get(redis, p["id"])
                if not now or now["run"] != run or now["status"] != expected:
                    stop.set()

        watcher = asyncio.create_task(watch())
        try:
            path, ai = await asyncio.to_thread(video_gen.animate, cfg, project.keyframe(p, i), motion,
                                               p["resolution"], float(p["lengths"][i]), dest, stop)
        except comfy.Stopped:
            log.info("Clip %s of project %s stopped by the user", i + 1, p["id"])
            dest.unlink(missing_ok=True)
            return
        finally:
            stop.set()
            watcher.cancel()
        now = await project.get(redis, p["id"])
        if not now or now["run"] != run or now["status"] != expected:  # stopped just before saving
            dest.unlink(missing_ok=True)
            return
        c = project.clip(now, i) or {"versions": [], "current": 0}
        c["versions"].append(str(path))
        c["current"] = len(c["versions"]) - 1
        c["motion"] = motion
        c["ai"] = ai
        await project.save(redis, p["id"], **{f"clip:{i}": c})
        p = await project.get(redis, p["id"])
        if job["mode"] == "gen":
            nxt = project.first_unfinished(p)
            if nxt is None:
                p = await project.bump(redis, p["id"], status="review")
            else:  # keep going by default: the next clip goes in the video line right away
                await jobs.enqueue(redis, clip_job(p, nxt))
        else:  # an edited clip: back to where the user was (paused or review)
            p = await project.bump(redis, p["id"], status=p.get("prev") or "paused", prev="", editing_index="")
        merged = await asyncio.to_thread(project.merge, cfg, p)
        await show_video(bot, redis, p, merged)
    except Exception:
        log.exception("Clip %s of project %s failed", i + 1, job["project"])
        p = await project.get(redis, job["project"])
        if p and p["status"] in ("generating", "editing"):
            back = "paused" if p["status"] == "generating" else (p.get("prev") or "paused")
            p = await project.bump(redis, p["id"], run=True, status=back, prev="", editing_index="")
            await refresh(bot, p, text="⚠️ " + t(p, "clip_failed") + "\n\n" + caption(p))


async def process(bot: Bot, redis: Redis, cfg: Config, job: dict) -> None:
    step = job.get("step")
    if step == "plan":
        await plan(bot, redis, cfg, job)
    elif step == "frame":
        await frame(bot, redis, cfg, job)
    elif step == "clip":
        await make_clip(bot, redis, cfg, job)
