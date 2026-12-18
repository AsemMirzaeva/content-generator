"""Telegram handlers: the user talks with the assistant, which asks what they want and confirms;
only then is a post (or an edit) queued for the worker.
"""

import logging
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.chat_action import ChatActionSender
from aiogram.utils.keyboard import InlineKeyboardBuilder
from redis.asyncio import Redis

from app import assistant, conversation, jobs, memory
from app.config import Config
from app.presets import PRESETS
from app.worker import VIDEO_NO, VIDEO_OFFER, VIDEO_YES, motion_prompt

log = logging.getLogger(__name__)

WELCOME = (
    "Hi! 👋 I make social media posts: an AI photo and a ready caption with hashtags, "
    "for Instagram, YouTube or Telegram.\n\n"
    "Tell me what you'd like to post, in any language. I'll ask a few questions to get it right, "
    "show you the plan, and create it once you say yes.\n\n"
    "Afterwards, just write what to change («make the cup red», «shorter caption»), "
    "or ask for «full quality» to get the original file.\n\n"
    "/new starts over · /preferences shows your saved preferences («use my preferences» applies them)"
)
OPTION = "opt:"
FORGET_PREFS = "prefs:forget"
DEFAULT_PRESET = "ig_post"  # if the assistant somehow creates without a format


def _options_keyboard(options: list[str]) -> InlineKeyboardMarkup | None:
    if not options:
        return None
    kb = InlineKeyboardBuilder()
    for i, option in enumerate(options):
        kb.row(InlineKeyboardButton(text=option, callback_data=f"{OPTION}{i}"))
    return kb.as_markup()


def _card(brief: list[dict[str, str]]) -> str:
    """The choices so far, shown under the assistant's message."""
    return ("\n\n📋\n" + "\n".join(f"• {b['label']}: {b['value']}" for b in brief)) if brief else ""


def _idea(history: list[dict[str, str]]) -> str:
    """What the user asked for in this conversation (kept with the post for later edits)."""
    said = [m["text"] for m in history if m["role"] == "user"][-6:]
    return " | ".join(said)[:500]


def build_router(bot: Bot, redis: Redis, cfg: Config) -> Router:
    router = Router()

    def allowed(user_id: int | None) -> bool:
        return not cfg.allowed_user_ids or user_id in cfg.allowed_user_ids

    async def queue_post(chat_id: int, turn: dict, history: list[dict[str, str]], brief: list[dict]) -> str:
        preset = PRESETS.get(turn["format"]) or PRESETS[DEFAULT_PRESET]
        status = await bot.send_message(chat_id, f"⏳ {preset.label}: in the queue…")
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "idea": _idea(history),
            "brief": brief,
            "preset": preset.key,
            # Without a caption (the small local AI sometimes skips it) the worker writes the whole plan itself.
            "plan": ({"image_prompt": turn["image_prompt"], "caption": turn["caption"], "hashtags": turn["hashtags"],
                      "video_prompt": turn["video_prompt"]}
                     if turn["caption"] else None),
        })
        if position > 1:
            await status.edit_text(f"⏳ {preset.label}: in the queue (position {position})…")
        log.info("Queued %s for chat %s (position %s)", preset.key, chat_id, position)
        return f"[Created the {preset.label}; it is being sent to the user. This post is done.]"

    async def queue_edit(chat_id: int, last: dict, turn: dict) -> str:
        preset = PRESETS[last["preset"]]
        target = turn["edit_target"]
        if turn["new_caption"] and not turn["edit_change"]:
            target = "caption"
        status = await bot.send_message(chat_id, "⏳ Editing…")
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "idea": last["idea"],
            "preset": preset.key,
            "base": last,
            "change": turn["edit_change"] or "Update the caption",
            "target": target,
            "new_caption": turn["new_caption"],
        })
        what = {"photo": "photo", "caption": "caption", "both": "photo and caption"}[target]
        await status.edit_text(f"✏️ Editing the {what} of your {preset.label}…"
                               + (f"\n⏳ In the queue (position {position})" if position > 1 else ""))
        log.info("Queued edit (%s) for chat %s: %s", target, chat_id, turn["edit_change"])
        return f"[Editing the {what} now.]"

    async def queue_video(chat_id: int, last: dict, turn: dict) -> str:
        image = Path(last["image_path"])
        preset = PRESETS.get(last["preset"]) or PRESETS[DEFAULT_PRESET]
        status = await bot.send_message(chat_id, f"⏳ {preset.label}: video in the queue…")
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "preset": preset.key,
            "video": True,
            "image_path": str(image),
            "motion": turn["video_prompt"] or motion_prompt(last, image),
            "seconds": turn["video_seconds"],
        })
        if position > 1:
            await status.edit_text(f"⏳ {preset.label}: video in the queue (position {position})…")
        log.info("Queued a video for chat %s from %s", chat_id, image.name)
        return "[Making the video now; it will be sent to the user.]"

    async def handle(chat_id: int, text: str, reply_to: Message) -> None:
        """One user message (typed, or a tapped option): get the assistant's turn and act on it."""
        history = await conversation.get_history(redis, chat_id)
        history.append({"role": "user", "text": text})
        last = await memory.get_last(redis, chat_id)
        prefs = await conversation.get_prefs(redis, chat_id)
        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            try:
                turn = await assistant.respond(cfg, history, last, prefs)
            except Exception as exc:
                log.exception("No AI answered: %s", exc)
                await reply_to.reply("⚠️ I can't think right now (no connection to the AI). Please try again in a minute.")
                return
        log.info("Assistant: %s (%s)", turn["action"], turn["reply"][:120])

        action = turn["action"]
        if action in ("edit", "full_quality", "video") and not last:
            action = "chat"
        # Merge with the choices so far: models sometimes return only what changed. A new value replaces the old.
        known = {b["key"]: b for b in await conversation.get_brief(redis, chat_id)}
        known.update({b["key"]: b for b in turn["brief"]})
        brief = [known[k] for k in assistant.BRIEF_KEYS if k in known]
        if history[0]["text"] == VIDEO_OFFER:  # talking about the video: only its choices on the card
            brief = [b for b in brief if b["key"] in assistant.VIDEO_KEYS]
        card = _card(brief) if action in ("chat", "create") else ""
        keyboard = _options_keyboard(turn["options"]) if action == "chat" else None
        sent = await reply_to.reply(turn["reply"] + card, reply_markup=keyboard)
        await conversation.save_options(redis, chat_id, sent.message_id if keyboard else None, turn["options"])

        note = ""
        if action == "chat":
            await conversation.save_brief(redis, chat_id, brief)
        elif action == "create":
            note = await queue_post(chat_id, turn, history, brief)
            await conversation.remember_prefs(redis, chat_id, brief)
            await conversation.save_brief(redis, chat_id, [])  # the next post starts fresh
        elif action == "edit":
            note = await queue_edit(chat_id, last, turn)
        elif action == "video":
            await conversation.save_brief(redis, chat_id, [])
            if last.get("image_path") and Path(last["image_path"]).exists():
                note = await queue_video(chat_id, last, turn)
            else:
                await bot.send_message(chat_id, "I don't have the file of your last photo anymore.")
        elif action == "full_quality":
            path = Path(last.get("image_path", ""))
            if last.get("image_path") and path.exists():
                await bot.send_document(chat_id, FSInputFile(path), caption="Full-quality file")
                note = "[Sent the full-quality file.]"
            else:
                await bot.send_message(chat_id, "I don't have the file of your last photo anymore.")
        history.append({"role": "model", "text": turn["reply"] + (f"\n{note}" if note else ""), "action": action})
        if action in ("create", "video"):
            # The session is finished: the next message starts a fresh conversation. The post's details stay
            # in LAST POST for when the user asks to change it.
            history = []
        await conversation.save_history(redis, chat_id, history)

    @router.message(CommandStart())
    @router.message(Command("help", "new"))
    async def start(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        await conversation.reset(redis, message.chat.id)
        await message.answer(WELCOME)

    @router.message(Command("preferences", "prefs"))
    async def preferences(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            return
        prefs = await conversation.get_prefs(redis, message.chat.id)
        if not prefs:
            await message.answer("I don't remember any preferences yet. They're saved when you create a post.")
            return
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(text="🗑 Forget them", callback_data=FORGET_PREFS))
        await message.answer("Your saved preferences (say «use my preferences» when you start a new post):"
                             + _card(prefs), reply_markup=kb.as_markup())

    @router.callback_query(F.data == FORGET_PREFS)
    async def forget_preferences(callback: CallbackQuery) -> None:
        await conversation.forget_prefs(redis, callback.message.chat.id)
        await callback.answer()
        await callback.message.edit_text("Done, I forgot your preferences. I'll ask about everything next time.")

    @router.message(F.text & ~F.text.startswith("/"))
    async def text_message(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        await handle(message.chat.id, message.text, message)

    @router.callback_query(F.data.startswith(VIDEO_YES))
    async def video_yes(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg = callback.message
        last = await memory.get_last(redis, msg.chat.id)
        # The assistant knows only the latest photo, so only its button works.
        if not last or Path(last.get("image_path", "")).stem != callback.data.removeprefix(VIDEO_YES):
            await callback.answer("This button is for an older photo. I can turn only your latest photo into a video.",
                                  show_alert=True)
            return
        await callback.answer()
        choice = "🎬 Yes, make a video"
        try:  # one tap: remove the buttons
            await msg.edit_text(f"{msg.text}\n\n👉 {choice}")
        except TelegramBadRequest:
            pass
        # The video talk starts here (like a new post): the assistant asks how it should move, then confirms.
        await conversation.save_history(redis, msg.chat.id, [{"role": "model", "text": VIDEO_OFFER, "action": "chat"}])
        await conversation.save_brief(redis, msg.chat.id, [])
        await handle(msg.chat.id, choice, msg)

    @router.callback_query(F.data == VIDEO_NO)
    async def video_no(callback: CallbackQuery) -> None:
        await callback.answer()
        try:
            await callback.message.edit_text(f"{callback.message.text}\n\n👉 No, thanks")
        except TelegramBadRequest:
            pass

    @router.callback_query(F.data.startswith(OPTION))
    async def option(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg = callback.message
        saved = await conversation.get_options(redis, msg.chat.id)
        i = int(callback.data.removeprefix(OPTION))
        if not saved or saved["message_id"] != msg.message_id or i >= len(saved["options"]):
            await callback.answer("This choice is outdated. Just type your answer.", show_alert=True)
            return
        choice = saved["options"][i]
        await callback.answer()
        await conversation.save_options(redis, msg.chat.id, None, [])  # one tap per question
        try:  # show what was chosen, remove the buttons
            await msg.edit_text(f"{msg.text}\n\n👉 {choice}")
        except TelegramBadRequest:
            pass
        await handle(msg.chat.id, choice, msg)

    return router
