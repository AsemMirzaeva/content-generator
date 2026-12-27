"""Telegram side of storyboard videos (see app/project.py): the description, the length, the storyboard's
buttons, Stop / Continue / Cancel, and editing or redoing a clip."""

import asyncio
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.chat_action import ChatActionSender
from redis.asyncio import Redis

from app import assistant, interview, jobs, memory, menu, project
from app.config import Config
from app.interview import Interview
from app.presets import PRESETS
from app.project import t
from app.project_worker import (LIVE, PREFIX, clip_job, data, keyboard, picker, redo_later, refresh, show_video,
                                versions_picker)

log = logging.getLogger(__name__)


class ProjectBot:
    def __init__(self, bot: Bot, redis: Redis, cfg: Config, questions: Interview) -> None:
        self.bot, self.redis, self.cfg = bot, redis, cfg
        self.questions = questions
        questions.handlers["video"] = self.questions_done
        self.scans: dict[str, asyncio.Task] = {}  # project -> the photo scan still running
        self.router = Router()
        self.router.callback_query.register(self.button, F.data.startswith(PREFIX))

    # ---- start and typed answers --------------------------------------------------------------------------

    async def start(self, chat_id: int, language: str | None, preset_key: str, resolution: str, idea: str = "",
                    first_frame: str = "", photo: str = "", seconds: int = 0,
                    scan: asyncio.Task | None = None) -> None:
        """Start a video project: length -> description -> questions -> storyboard, asking only for what isn't
        given. first_frame: a photo that becomes shot 1's frame; scan: its description, still being made."""
        pid = await project.create(self.redis, chat_id, preset_key, resolution, language, first_frame, photo)
        if scan is not None:
            self.scans[pid] = scan

            async def keep_description() -> None:
                try:
                    description = await scan
                except Exception as exc:
                    log.warning("Photo scan of project %s failed: %r", pid, exc)
                    return
                finally:
                    self.scans.pop(pid, None)
                if description:
                    await project.save(self.redis, pid, photo=description)

            asyncio.create_task(keep_description())
        log.info("Chat %s started video project %s (%s, %s, photo: %s)", chat_id, pid, preset_key, resolution,
                 bool(first_frame))
        p = await project.bump(self.redis, pid, idea=idea[:1500],
                               want_seconds=seconds if project.MIN_SECONDS <= seconds <= project.MAX_SECONDS else 0)
        await self.next_step(p)

    async def next_step(self, p: dict) -> None:
        """Ask for the first thing still missing (length, then description, then the questions); then plan."""
        if not p.get("want_seconds"):
            p = await project.bump(self.redis, p["id"], awaiting="length")
            await self.ask_length(p)
        elif not p.get("idea"):
            await project.bump(self.redis, p["id"], awaiting="describe")
            await self.bot.send_message(p["chat_id"], t(p, "describe_photo" if p.get("first_frame") else "describe"))
        elif not p.get("questioned"):
            p = await project.bump(self.redis, p["id"], questioned=1, awaiting="questions")
            await self.questions.start(p["chat_id"], "video", p["language"], p["idea"], ref=p["id"],
                                       has_photo=bool(p.get("first_frame")), photo=p.get("photo", ""),
                                       scan=self.scans.get(p["id"]))
        else:
            await self.choose_length(p, p["want_seconds"])

    async def questions_done(self, chat_id: int, s: dict, reply_to: Message) -> None:
        """The questions are answered (or Enough): the style and the answers go into the plan."""
        p = await project.get(self.redis, s["ref"])
        if not p or p["status"] != "draft" or p["chat_id"] != chat_id:
            return
        details = interview.summary(s["answers"])
        look = interview.look_change(s["answers"]) if p.get("first_frame") else ""
        style = interview.style_of(s["answers"], "video")
        if p.get("first_frame") and not style:
            style = project.STYLES["photo"][0]  # skipped with a photo: keep its look
        p = await project.bump(self.redis, p["id"], style=style, details=details, look_change=look, awaiting="")
        log.info("Project %s answers: style %r, look %r, details:\n%s", p["id"], style, look, details)
        await self.choose_length(p, p["want_seconds"])

    async def set_length(self, p: dict, seconds: int) -> None:
        p = await project.bump(self.redis, p["id"], want_seconds=seconds)
        await self.next_step(p)

    async def on_text(self, message: Message) -> bool:
        """A typed message while a project waits for one. Returns False if it isn't for the project."""
        chat_id = message.chat.id
        p = await project.active(self.redis, chat_id)
        if not p or p["status"] not in LIVE:
            if p:
                await project.clear_active(self.redis, chat_id)
            return False
        awaiting, text = p.get("awaiting", ""), message.text.strip()
        if awaiting == "describe":
            p = await project.bump(self.redis, p["id"], idea=text[:1500])
            await self.next_step(p)
        elif awaiting == "style":
            await self.choose_style(p, text[:200], text[:60])
        elif awaiting == "length":
            number = re.search(r"\d+", text)
            seconds = int(number.group()) if number else 0
            if not project.MIN_SECONDS <= seconds <= project.MAX_SECONDS:
                await message.reply(t(p, "bad_length"))
            else:
                await self.set_length(p, seconds)
        elif awaiting.startswith("frame:") and p["status"] == "storyboard_ready":
            i = int(awaiting.split(":")[1])
            await self.queue_frame(p, i, change=text)
        elif awaiting.startswith("clip:") and p["status"] in ("paused", "review"):
            await self.edit_clip(p, int(awaiting.split(":")[1]), text, message)
        else:
            await message.reply(t(p, "use_buttons"))
        return True

    async def ask_style(self, p: dict) -> None:
        keys = [k for k in project.STYLES if k != "photo" or p.get("first_frame")]
        buttons = [InlineKeyboardButton(text=project.style_label(k, p["language"]),
                                        callback_data=data(p, "style", list(project.STYLES).index(k))) for k in keys]
        rows = [buttons[k:k + 2] for k in range(0, len(buttons), 2)]
        await self.bot.send_message(p["chat_id"], t(p, "style"), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

    async def choose_style(self, p: dict, style: str, label: str) -> None:
        """The style is set (a button's description, or what they typed): then whatever is still missing."""
        p = await project.bump(self.redis, p["id"], style=style)
        log.info("Project %s style: %s", p["id"], style)
        await self.next_step(p)

    async def ask_length(self, p: dict) -> None:
        buttons = [InlineKeyboardButton(text=t(p, "len_btn", n=n), callback_data=data(p, "len", n))
                   for n in project.LENGTH_BUTTONS]
        await self.bot.send_message(p["chat_id"], t(p, "length"),
                                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[buttons]))

    async def choose_length(self, p: dict, seconds: int) -> None:
        lengths = project.split_duration(seconds)
        p = await project.bump(self.redis, p["id"], seconds=seconds, lengths=lengths, awaiting="")
        await self.bot.send_message(p["chat_id"], t(p, "plan", seconds=seconds))
        status = await self.bot.send_message(p["chat_id"], t(p, "planning"))
        await jobs.enqueue(self.redis, {"project": p["id"], "step": "plan", "chat_id": p["chat_id"],
                                        "preset": p["preset"], "status_message_id": status.message_id})
        log.info("Project %s: %s s = %s", p["id"], seconds, lengths)

    async def queue_frame(self, p: dict, i: int, change: str = "") -> None:
        """Redraw or edit one keyframe. The storyboard's buttons are off until the new frame is there."""
        p = await project.bump(self.redis, p["id"], awaiting="")
        if p.get("control_id"):
            try:
                await self.bot.edit_message_reply_markup(chat_id=p["chat_id"], message_id=p["control_id"],
                                                         reply_markup=None)
            except TelegramBadRequest:
                pass
        status = await self.bot.send_message(p["chat_id"], t(p, "frame_working", n=i + 1))
        await jobs.enqueue(self.redis, {"project": p["id"], "step": "frame", "chat_id": p["chat_id"],
                                        "preset": p["preset"], "index": i, "change": change,
                                        "status_message_id": status.message_id})

    async def edit_clip(self, p: dict, i: int, change: str, message: Message) -> None:
        """The user wrote what to change in clip i: an AI turns it into new motion (and, if needed, an edit of
        the clip's first frame); only that clip is made again."""
        shot = p["shots"][i]
        motion = (project.clip(p, i) or {}).get("motion") or shot["motion"]
        try:
            async with ChatActionSender.typing(bot=self.bot, chat_id=p["chat_id"]):
                changed = await assistant.clip_change(self.cfg, shot["image"], motion, change)
        except Exception as exc:
            log.warning("No AI could rewrite the clip's motion: %r", exc)
            changed = {"motion": f"{motion}. {change}", "image_change": ""}
            await message.reply(t(p, "no_ai_change"))
        log.info("Project %s clip %s change: %s", p["id"], i + 1, changed)
        await self.remake(p, i, changed["motion"], changed["image_change"])

    async def remake(self, p: dict, i: int, motion: str, image_change: str = "") -> None:
        p = await project.bump(self.redis, p["id"], status="editing", prev=p["status"], editing_index=i,
                               awaiting="")
        await jobs.enqueue(self.redis, clip_job(p, i, mode="edit", motion=motion, image_change=image_change))
        await refresh(self.bot, p)

    # ---- buttons --------------------------------------------------------------------------------------------

    async def button(self, callback: CallbackQuery) -> None:
        parts = callback.data.removeprefix(PREFIX).split(":")
        action, pid = parts[0], parts[1] if len(parts) > 1 else ""
        numbers = [int(x) for x in parts[3:] if x.isdigit()]
        p = await project.get(self.redis, pid)
        if not p or len(parts) < 3 or str(p["ver"]) != parts[2] or p["chat_id"] != callback.message.chat.id:
            await callback.answer(t(p, "outdated") if p else "This button is outdated.", show_alert=True)
            return
        await callback.answer()
        msg = callback.message
        status = p["status"]

        if action == "style" and status == "draft" and p.get("awaiting") == "style" and numbers \
                and numbers[0] < len(project.STYLES):
            key = list(project.STYLES)[numbers[0]]
            label = project.style_label(key, p["language"])
            try:
                await msg.edit_text(f"{msg.text}\n\n👉 {label}")
            except TelegramBadRequest:
                pass
            await self.choose_style(p, project.STYLES[key][0], label)

        elif action == "len" and status == "draft" and p.get("awaiting") == "length" and numbers:
            try:
                await msg.edit_text(f"{msg.text}\n\n👉 {t(p, 'len_btn', n=numbers[0])}")
            except TelegramBadRequest:
                pass
            await self.set_length(p, numbers[0])

        elif action == "stock" and status == "draft" and p.get("awaiting") == "stock" and numbers:
            choice = numbers[0]
            label = t(p, "stock_ai") if choice >= len(p.get("stock") or []) else str(choice + 1)
            p = await project.bump(self.redis, p["id"], awaiting="")  # the other buttons stop working
            try:
                await msg.edit_text(f"{msg.text}\n\n👉 {label}")
            except TelegramBadRequest:
                pass
            status_msg = await self.bot.send_message(p["chat_id"], t(p, "making"))
            await jobs.enqueue(self.redis, {"project": p["id"], "step": "stock", "chat_id": p["chat_id"],
                                            "preset": p["preset"], "choice": choice,
                                            "status_message_id": status_msg.message_id})

        elif action == "approve" and status == "storyboard_ready":
            p = await project.bump(self.redis, p["id"], run=True, status="generating", awaiting="")
            await jobs.enqueue(self.redis, clip_job(p, 0))
            await refresh(self.bot, p)

        elif action == "frames" and status == "storyboard_ready" and numbers:
            kind = "fredo" if numbers[0] else "fedit"
            await self._markup(msg, picker(p, kind, list(range(len(p["lengths"])))))

        elif action == "fedit" and status == "storyboard_ready" and numbers:
            await project.save(self.redis, p["id"], awaiting=f"frame:{numbers[0]}")
            await self._activate(p)
            await self._markup(msg, keyboard(p))
            await self.bot.send_message(p["chat_id"], t(p, "write_frame", n=numbers[0] + 1))

        elif action == "fredo" and status == "storyboard_ready" and numbers:
            await self.queue_frame(p, numbers[0])

        elif action == "stop" and status == "generating":
            p = await project.bump(self.redis, p["id"], run=True, status="paused")
            log.info("Project %s paused", p["id"])
            await refresh(self.bot, p)

        elif action == "continue" and status == "paused":
            nxt = project.first_unfinished(p)
            if nxt is None:
                p = await project.bump(self.redis, p["id"], status="review", awaiting="")
            else:
                p = await project.bump(self.redis, p["id"], run=True, status="generating", awaiting="")
                await jobs.enqueue(self.redis, clip_job(p, nxt))
            await refresh(self.bot, p)

        elif action == "cancel" and status in ("paused", "storyboard_ready"):
            p = await project.bump(self.redis, p["id"], run=True, status="cancelled", awaiting="")
            await self._forget(p)
            await refresh(self.bot, p)

        elif action == "clips" and status in ("paused", "review") and numbers:
            kind = "credo" if numbers[0] else "cedit"
            await self._markup(msg, picker(p, kind, project.finished(p)))

        elif action == "cedit" and status in ("paused", "review") and numbers:
            await project.save(self.redis, p["id"], awaiting=f"clip:{numbers[0]}")
            await self._activate(p)
            await self._markup(msg, keyboard(p))
            await self.bot.send_message(p["chat_id"], t(p, "write_clip", n=numbers[0] + 1) + self._later_note(p, numbers[0]))

        elif action == "credo" and status in ("paused", "review") and numbers:
            i = numbers[0]
            c = project.clip(p, i)
            if c and len(c["versions"]) > 1:  # earlier versions are kept: offer them too
                await self._markup(msg, versions_picker(p, i))
                await self.bot.send_message(p["chat_id"], t(p, "versions", n=i + 1, count=len(c["versions"]))
                                            + self._later_note(p, i))
            else:
                await self.remake(p, i, (c or {}).get("motion") or p["shots"][i]["motion"])

        elif action == "new" and status in ("paused", "review") and numbers:
            i = numbers[0]
            await self.remake(p, i, (project.clip(p, i) or {}).get("motion") or p["shots"][i]["motion"])

        elif action == "use" and status in ("paused", "review") and len(numbers) == 2:
            i, k = numbers
            c = project.clip(p, i)
            if c and k < len(c["versions"]) and k != c["current"]:
                c["current"] = k
                await project.save(self.redis, p["id"], **{f"clip:{i}": c})
                p = await redo_later(self.redis, await project.get(self.redis, p["id"]), i, status)
                await show_video(self.bot, self.redis, p, await asyncio.to_thread(project.merge, self.cfg, p))

        elif action == "finish" and status == "review":
            p = await project.bump(self.redis, p["id"], status="done", awaiting="")
            await refresh(self.bot, p)
            await self.finish(p)

        elif action == "back":
            await self._markup(msg, keyboard(p))

    async def finish(self, p: dict) -> None:
        """The video is accepted: its caption is sent, and it becomes a post in History."""
        merged = await asyncio.to_thread(project.merge, self.cfg, p)
        preset = PRESETS[p["preset"]]
        language = p["language"] or None
        if p.get("caption"):
            await self.bot.send_message(p["chat_id"], p["caption"], reply_markup=menu.keyboard(language, True))
        await memory.save_last(self.redis, p["chat_id"], {
            "id": f"project_{p['id']}", "idea": p["idea"], "preset": preset.key,
            "image_prompt": p["shots"][0]["image"], "caption": p.get("caption", ""),
            "image_path": str(project.keyframe(p, 0)), "video_path": str(merged), "resolution": p["resolution"],
            "video_prompt": p["shots"][0]["motion"], "project": p["id"], "video_seconds": p["seconds"],
            "brief": [{"key": "format", "label": menu.text(language, "format"), "value": preset.label}]})
        await self._forget(p)
        log.info("Project %s finished: %s", p["id"], merged.name)

    @staticmethod
    def _later_note(p: dict, i: int) -> str:
        return f"\n\n{t(p, 'later_redo')}" if any(j > i for j in project.finished(p)) else ""

    async def _markup(self, msg: Message, markup: InlineKeyboardMarkup | None) -> None:
        try:
            await msg.edit_reply_markup(reply_markup=markup)
        except TelegramBadRequest:
            pass

    async def _activate(self, p: dict) -> None:
        """This project gets the chat's next typed message."""
        await self.redis.set(project.ACTIVE_KEY.format(chat_id=p["chat_id"]), p["id"], ex=project.KEEP_SECONDS)

    async def _forget(self, p: dict) -> None:
        active = await project.active(self.redis, p["chat_id"])
        if active and active["id"] == p["id"]:
            await project.clear_active(self.redis, p["chat_id"])
