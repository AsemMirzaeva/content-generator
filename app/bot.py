"""Telegram handlers: understand each message, then start a new post, edit the last one, or answer."""

import logging
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from redis.asyncio import Redis

from app import captions, jobs, memory
from app.config import Config
from app.presets import PRESETS

log = logging.getLogger(__name__)

WELCOME = (
    "Hi! Send me an idea for a post, in any language. For example:\n"
    "«Morning coffee in a cozy café, warm sunlight»\n\n"
    "I'll ask where you'll post it, then send you an AI photo in the right size "
    "and a ready-made caption with hashtags.\n\n"
    "Then just write what to change («make the cup red», «shorter caption»), "
    "and I'll edit that same photo. Ask for «full quality» to get the original file."
)
EDIT_LAST = "edit_last"


def _formats_keyboard(with_edit_button: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for preset in PRESETS.values():
        kb.add(InlineKeyboardButton(text=f"{preset.label} ({preset.size})", callback_data=f"fmt:{preset.key}"))
    if with_edit_button:
        kb.add(InlineKeyboardButton(text="✏️ No, edit my last post", callback_data=EDIT_LAST))
    kb.adjust(1)
    return kb.as_markup()


def build_router(redis: Redis, cfg: Config) -> Router:
    router = Router()

    def allowed(user_id: int | None) -> bool:
        return not cfg.allowed_user_ids or user_id in cfg.allowed_user_ids

    async def queue_edit(chat_id: int, status: Message, last: dict, change: str, target: str) -> None:
        preset = PRESETS[last["preset"]]
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "idea": last["idea"],
            "preset": preset.key,
            "base": last,
            "change": change,
            "target": target,
        })
        what = {"photo": "photo", "caption": "caption", "both": "photo and caption"}[target]
        await status.edit_text(
            f"✏️ Editing the {what} of your last {preset.label}: {change}\n⏳ In the queue (position {position})…"
        )
        log.info("Queued edit (%s) for chat %s: %s", target, chat_id, change)

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def start(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        await message.answer(WELCOME)

    @router.message(F.text & ~F.text.startswith("/"))
    async def text_message(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return

        last = await memory.get_last(redis, message.chat.id)
        if last is None:  # nothing to refer to yet: it's a new idea
            await message.reply("Where will you post it?", reply_markup=_formats_keyboard())
            return

        thinking = await message.reply("🤔 Reading your message…")
        try:
            decision = await captions.understand(cfg, last, message.text)
        except Exception as exc:
            log.warning("Couldn't understand the message, treating it as a new idea: %s", exc)
            decision = {"intent": "new_idea", "target": "photo", "change": "", "answer": ""}
        log.info("Message understood as %s: %s", decision["intent"], decision["change"] or decision["answer"])

        if decision["intent"] == "edit":
            await queue_edit(message.chat.id, thinking, last, decision["change"] or message.text, decision["target"])
        elif decision["intent"] == "full_quality":
            path = Path(last.get("image_path", ""))
            if last.get("image_path") and path.exists():
                await message.answer_document(FSInputFile(path), caption="Full-quality file")
                await thinking.delete()
            else:
                await thinking.edit_text("I don't have the file of your last photo anymore. Send a new idea.")
        elif decision["intent"] == "question" and decision["answer"]:
            await thinking.edit_text(decision["answer"])
        else:
            await thinking.edit_text("Where will you post it?", reply_markup=_formats_keyboard(with_edit_button=True))

    @router.callback_query(F.data.startswith("fmt:"))
    async def choose_format(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        preset = PRESETS.get(callback.data.removeprefix("fmt:"))
        msg = callback.message
        source = getattr(msg, "reply_to_message", None)
        if preset is None or source is None or not source.text:
            await callback.answer("Please send your idea again.", show_alert=True)
            return

        position = await jobs.enqueue(redis, {
            "chat_id": msg.chat.id,
            "status_message_id": msg.message_id,
            "idea": source.text,
            "preset": preset.key,
        })
        await msg.edit_text(f"⏳ {preset.label}: in the queue (position {position})…")
        await callback.answer()
        log.info("Queued %s for chat %s (position %s)", preset.key, msg.chat.id, position)

    @router.callback_query(F.data == EDIT_LAST)
    async def edit_last(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg = callback.message
        source = getattr(msg, "reply_to_message", None)
        last = await memory.get_last(redis, msg.chat.id)
        if source is None or not source.text or last is None:
            await callback.answer("There's no post to edit. Send a new idea.", show_alert=True)
            return
        await callback.answer()
        await msg.edit_text("🤔 Preparing the edit…")
        try:
            edit = await captions.to_edit(cfg, last, source.text)
        except Exception as exc:
            log.warning("Couldn't turn the message into an edit, using it as is: %s", exc)
            edit = {"change": source.text, "target": "photo"}
        await queue_edit(msg.chat.id, msg, last, edit["change"], edit["target"])

    return router
