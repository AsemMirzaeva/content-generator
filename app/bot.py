"""Telegram handlers: the user talks with the assistant, which asks what they want and confirms;
only then is a post (or an edit) queued for the worker.
"""

import asyncio
import logging
import re
import time
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.chat_action import ChatActionSender
from aiogram.utils.keyboard import InlineKeyboardBuilder
from redis.asyncio import Redis

from app import assistant, conversation, image_gen, interview, jobs, memory, menu, project
from app.config import Config
from app.interview import Interview
from app.project_bot import ProjectBot
from app.presets import (CHOICES, PLATFORM_BUTTONS, PRESETS, VIDEO_SIZES, nearest_size, resolution_of,
                         size_label)
from app.worker import REMAKE, VIDEO_NO, preview, VIDEO_OFFER, VIDEO_YES, _offer_video, motion_prompt, size_keyboard

log = logging.getLogger(__name__)

WELCOME_LINE = "👋 Welcome to AI Content Creator!"
GREETING = (
    "Choose your language · Выберите язык · Tilni tanlang\n"
    "Not listed? Type it · Нет в списке? Напишите · Yo'qmi? Yozing"
)
LANG = "lang:"
LANGUAGES = {  # callback code -> (button, language name for the assistant)
    "ru": ("🇷🇺 Русский", "Russian"),
    "en": ("🇬🇧 English", "English"),
    "uz": ("🇺🇿 O'zbekcha", "Uzbek"),
}
WELCOME = {
    "English": (
        "Great! 👋 I make social media posts: an AI photo and a ready caption with hashtags, "
        "for Instagram, YouTube or Telegram.\n\n"
        "Tell me what you'd like to post. I'll ask a few questions to get it right, "
        "show you the plan, and create it once you say yes.\n\n"
        "Afterwards, just write what to change («make the cup red», «shorter caption»), "
        "or ask for «full quality» to get the original file.\n\n"
        "Use the buttons below (or Menu) for a new post, your history or the language."
    ),
    "Russian": (
        "Отлично! 👋 Я делаю посты для соцсетей: AI-фото и готовую подпись с хэштегами "
        "для Instagram, YouTube или Telegram.\n\n"
        "Напишите, какой пост вы хотите. Я задам пару вопросов, покажу план "
        "и создам пост, когда вы подтвердите.\n\n"
        "Потом просто напишите, что изменить («сделай чашку красной», «подпись короче»), "
        "или попросите «полное качество», чтобы получить исходный файл.\n\n"
        "Кнопки внизу (или «Меню»): новый пост, история или язык."
    ),
    "Uzbek": (
        "Ajoyib! 👋 Men ijtimoiy tarmoqlar uchun post tayyorlayman: Instagram, YouTube yoki Telegram uchun "
        "AI rasm va heshteglar bilan tayyor matn.\n\n"
        "Qanday post kerakligini yozing. Men bir nechta savol beraman, rejani ko'rsataman "
        "va siz tasdiqlaganingizdan keyin postni yarataman.\n\n"
        "Keyin nimani o'zgartirish kerakligini yozing («finjonni qizil qil», «matnni qisqartir») "
        "yoki asl faylni olish uchun «to'liq sifat» deb yozing.\n\n"
        "Pastdagi tugmalar (yoki «Menyu»): yangi post, tarix yoki til."
    ),
}
MAX_LANGUAGE_NAME = 40
HISTORY = "hist:"  # + the post's id
PLATFORM = "np:"  # + platform code; then "np:<platform>:photo" or ":video"
WIZ = "wiz:"  # + the option's number, or "create" / "change"
UPLOAD = "up:"  # + platform code; then "up:<platform>:edit" / ":video" / ":caption"
UPLOAD_ACTIONS = ("edit", "video", "caption")
VIDEO_LEN = "vlen:"  # + "3" or "5" (seconds)
NEW_SIZE = "nsize:"  # + platform code + ":" + "p" or "v" (photo/video) + ":" + a key of VIDEO_SIZES
VIDEO_GO = "vgo"
IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}  # images accepted as files
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # bots can't download bigger files from Telegram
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


SECONDS_SAID = re.compile(r"(\d{1,3})\s*-?\s*(?:s\b|sec|second|сек|с\b|soniya|sekund)", re.IGNORECASE)


def _seconds_said(history: list[dict[str, str]]) -> int:
    """A video length the user typed in this conversation ("10 seconds", "15 сек", "20 soniya"), newest first."""
    for m in reversed(history):
        if m["role"] == "user" and (found := SECONDS_SAID.findall(m["text"])):
            return int(found[-1])
    return 0


def _video_preset(*keys: str) -> str:
    """The video format of the first given format's platform (Instagram post -> Reel); Instagram Reel if none."""
    for key in keys:
        preset = PRESETS.get(key or "")
        if preset:
            return next(video for photo, video in CHOICES.values() if preset.key in (photo, video))
    return "ig_reel"


def _languages_keyboard() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for code, (button, _) in LANGUAGES.items():
        kb.button(text=button, callback_data=f"{LANG}{code}")
    kb.adjust(3)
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
    questions = Interview(bot, redis, cfg)  # the questions before a photo or video is made
    router.include_router(questions.router)
    videos = ProjectBot(bot, redis, cfg, questions)  # storyboard videos: their buttons, and typed answers
    router.include_router(videos.router)

    def allowed(user_id: int | None) -> bool:
        return not cfg.allowed_user_ids or user_id in cfg.allowed_user_ids

    # Photo scans started in the background the moment a photo arrives (chat id -> {"raw": path, "task": task}),
    # so the description is ready by the time the user has tapped the buttons and typed.
    scans: dict[int, dict] = {}

    def start_scan(chat_id: int, raw: Path) -> None:
        old = scans.pop(chat_id, None)
        if old and not old["task"].done():
            old["task"].cancel()  # a newer photo replaces it
        scans[chat_id] = {"raw": str(raw), "task": asyncio.create_task(assistant.describe_photo(cfg, raw))}
        log.info("Chat %s: scanning %s in the background", chat_id, raw.name)

    async def scanned(chat_id: int, raw: Path, fallback: Path) -> str:
        """The photo's description: the background scan's result (waiting for the rest if it isn't finished),
        or, if there is none (e.g. the bot restarted), a scan now."""
        scan = scans.get(chat_id)
        if scan and scan["raw"] == str(raw):
            started = time.monotonic()
            try:
                description = await scan["task"]
            except (asyncio.CancelledError, Exception) as exc:
                log.warning("Background scan failed, scanning again: %r", exc)
            else:
                log.info("Chat %s: background scan used (waited %.1f s)", chat_id, time.monotonic() - started)
                if description:
                    return description
        return await assistant.describe_photo(cfg, fallback)

    async def queue_post(chat_id: int, turn: dict, history: list[dict[str, str]], brief: list[dict]) -> str:
        preset = PRESETS.get(turn["format"]) or PRESETS[DEFAULT_PRESET]
        status = await bot.send_message(chat_id, f"⏳ {preset.label}: in the queue…")
        size = await conversation.get_size(redis, chat_id)  # chosen with the size buttons (None: the format's)
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "idea": _idea(history),
            "brief": brief,
            "preset": preset.key,
            "resolution": size,  # the video size chosen with the buttons (None: the format's)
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
        size = resolution_of(last)  # the photo was made in the chosen size, so the video has it too
        if not turn["video_prompt"] and not last.get("video_prompt"):
            # No motion planned for this photo (e.g. the user's own photo): an AI looks at it and describes how
            # its real objects should move. Otherwise the video AI guesses (jets ended up flapping like birds).
            described = await assistant.motion_for_photo(cfg, image)
            if described:
                log.info("Motion written from the photo: %s", described)
                last = {**last, "video_prompt": described}
                await memory.save_last(redis, chat_id, last)
        status = await bot.send_message(chat_id, f"⏳ {preset.label}: video in the queue…")
        position = await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "preset": preset.key,
            "video": True,
            "image_path": str(image),
            "motion": turn["video_prompt"] or motion_prompt(last, image),
            "seconds": turn["video_seconds"],
            "size": size,
        })
        if position > 1:
            await status.edit_text(f"⏳ {preset.label}: video in the queue (position {position})…")
        log.info("Queued a video for chat %s from %s", chat_id, image.name)
        return "[Making the video now; it will be sent to the user.]"

    async def start_video(chat_id: int, language: str | None, turn: dict, last: dict | None, text: str) -> str:
        """The assistant decided on a video: a storyboard project starts (from the last photo, if it's about it)."""
        image = Path((last or {}).get("image_path") or "")
        from_photo = bool(turn["use_photo"] and last and last.get("image_path") and image.exists())
        brief = await conversation.get_brief(redis, chat_id)
        format_from_brief = next((p.key for p in PRESETS.values() for b in brief
                                  if b["key"] == "format" and b["value"] == p.label), "")
        preset_key = _video_preset(turn["format"], last["preset"] if from_photo else "", format_from_brief)
        if from_photo:
            resolution = resolution_of(last)
            photo = last.get("description") or last.get("image_prompt", "").split(" | edited:")[0]
        else:
            resolution = await conversation.get_size(redis, chat_id) or PRESETS[preset_key].resolution
            photo = ""
        await videos.start(chat_id, language, preset_key, resolution, idea=turn["video_idea"] or text,
                           first_frame=str(image) if from_photo else "", photo=photo,
                           seconds=turn["story_seconds"])
        return "[Started the video: the bot now asks the length and shows one frame per shot to approve.]"

    async def handle(chat_id: int, text: str, reply_to: Message) -> None:
        """One user message (typed, or a tapped option): get the assistant's turn and act on it."""
        history = await conversation.get_history(redis, chat_id)
        history.append({"role": "user", "text": text})
        last = await memory.get_last(redis, chat_id)
        prefs = await conversation.get_prefs(redis, chat_id)
        language = await conversation.get_language(redis, chat_id)
        posts = await memory.get_posts(redis, chat_id)
        chosen = await conversation.get_brief(redis, chat_id)
        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            try:
                turn = await assistant.respond(cfg, history, last, prefs, language, posts, chosen)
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
        elif action == "storyboard":
            await conversation.save_brief(redis, chat_id, [])
            turn["story_seconds"] = turn["story_seconds"] or _seconds_said(history)
            note = await start_video(chat_id, language, turn, last, text)
        elif action == "full_quality":
            path = Path(last.get("image_path", ""))
            if last.get("image_path") and path.exists():
                await bot.send_document(chat_id, FSInputFile(path), caption="Full-quality file")
                note = "[Sent the full-quality file.]"
            else:
                await bot.send_message(chat_id, "I don't have the file of your last photo anymore.")
        history.append({"role": "model", "text": turn["reply"] + (f"\n{note}" if note else ""), "action": action})
        if action in ("create", "video", "storyboard"):
            # The session is finished: the next message starts a fresh conversation. The post's details stay
            # in LAST POST for when the user asks to change it.
            history = []
        await conversation.save_history(redis, chat_id, history)

    async def welcome(chat_id: int, language: str, reply_to: Message) -> None:
        """After the language is set: the fixed welcome for the three listed languages; for any other
        language the assistant greets the user, since it can write in it. Either way the keyboard
        (New post, Language, and History if they have posts) comes with it and stays."""
        keyboard = menu.keyboard(language, has_history=bool(await memory.get_posts(redis, chat_id)))
        if language in WELCOME:
            await bot.send_message(chat_id, WELCOME[language], reply_markup=keyboard)
        else:
            await bot.send_message(chat_id, menu.text(language, "language_set", language=language),
                                   reply_markup=keyboard)
            await handle(chat_id, "👋", reply_to)

    async def show_history(message: Message) -> None:
        chat_id = message.chat.id
        language = await conversation.get_language(redis, chat_id)
        posts = await memory.get_posts(redis, chat_id)
        if not posts:
            await message.answer(menu.text(language, "history_empty"))
            return
        lines, kb = [], InlineKeyboardBuilder()
        for i, p in enumerate(posts, 1):
            preset = PRESETS.get(p.get("preset", ""))
            when = time.strftime("%d.%m", time.localtime(p["created"])) if p.get("created") else ""
            about = next((b["value"] for b in p.get("brief", []) if b["key"] == "subject"), "") \
                or (p.get("caption") or p.get("idea") or "").strip().split("\n")[0]
            lines.append(f"{i}. {when} · {preset.label if preset else ''} · {about[:60]}")
            kb.button(text=str(i), callback_data=f"{HISTORY}{p['id']}")
        kb.adjust(5)
        await message.answer(menu.text(language, "history_title") + "\n\n" + "\n".join(lines),
                             reply_markup=kb.as_markup())

    @router.message(CommandStart())
    @router.message(Command("language", "lang"))
    async def start(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        await conversation.reset(redis, message.chat.id)
        await conversation.wait_for_language(redis, message.chat.id)
        # The welcome line replaces any old two-row keyboard with the compact one-row keyboard.
        language = await conversation.get_language(redis, message.chat.id)
        has_history = bool(await memory.get_posts(redis, message.chat.id))
        await message.answer(WELCOME_LINE, reply_markup=menu.keyboard(language, has_history))
        await message.answer(GREETING, reply_markup=_languages_keyboard())

    async def fresh_start(chat_id: int) -> None:
        """Everything from scratch (a new photo, New post, /new): the talk, the button questions, the chosen
        size, a waiting photo, and the current post are forgotten. Past posts stay in History; preferences stay."""
        await conversation.reset(redis, chat_id)
        await conversation.clear_video_choice(redis, chat_id)
        await conversation.clear_upload(redis, chat_id)
        await conversation.set_size(redis, chat_id, None)
        await memory.clear_last(redis, chat_id)
        await conversation.stop_waiting_for_language(redis, chat_id)  # a typed message is no language name
        await project.clear_active(redis, chat_id)  # a video project keeps going; typing no longer goes to it
        await questions.clear(chat_id)  # unanswered questions are dropped

    async def adopt_upload(chat_id: int) -> None:
        """The user sent a photo and then typed instead of tapping the buttons: the photo becomes the current
        post (its own shape), so what they typed is about THIS photo."""
        upload = await conversation.get_upload(redis, chat_id)
        if not upload or not Path(upload["raw"]).exists():
            return
        raw = Path(upload["raw"])
        language = await conversation.get_language(redis, chat_id)
        preset = PRESETS["ig_post"]
        resolution = nearest_size(*await asyncio.to_thread(image_gen.image_size, raw))
        path = await asyncio.to_thread(image_gen.prepare_upload, cfg, raw, resolution, preset.key)
        await memory.save_last(redis, chat_id, {
            "id": path.stem, "idea": "the user's own photo", "preset": preset.key, "image_prompt": "",
            "caption": "", "image_path": str(path), "uploaded": True, "resolution": resolution, "fresh": True,
            "description": await scanned(chat_id, raw, path),  # the chat AI can't see the photo
            "brief": [{"key": "format", "label": menu.text(language, "format"), "value": preset.label}]})
        await conversation.clear_upload(redis, chat_id)  # its platform buttons stop working
        log.info("Chat %s typed after sending a photo: working on %s", chat_id, path.name)

    @router.message(Command("new"))
    async def new(message: Message) -> None:
        """New post: forget the current talk and ask straight away what they want to post."""
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        chat_id = message.chat.id
        await fresh_start(chat_id)
        language = await conversation.get_language(redis, chat_id)
        if not language:  # never chose one: ask first
            await start(message)
            return
        kb = InlineKeyboardBuilder()
        for code, button in PLATFORM_BUTTONS.items():
            kb.button(text=button, callback_data=f"{PLATFORM}{code}")
        kb.adjust(3)
        await message.answer(menu.text(language, "ask_platform"), reply_markup=kb.as_markup())

    @router.message(Command("history"))
    async def history_command(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        await show_history(message)

    @router.message(Command("help"))
    async def help_(message: Message) -> None:
        """How the bot works, in the chosen language."""
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        language = await conversation.get_language(redis, message.chat.id)
        if not language:
            await start(message)
            return
        await welcome(message.chat.id, language, message)

    @router.callback_query(F.data.startswith(LANG))
    async def language_chosen(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        code = callback.data.removeprefix(LANG)
        if code not in LANGUAGES:
            await callback.answer()
            return
        button, language = LANGUAGES[code]
        await callback.answer()
        await conversation.set_language(redis, callback.message.chat.id, language)
        try:  # show the choice, remove the buttons
            await callback.message.edit_text(f"{callback.message.text}\n\n👉 {button}")
        except TelegramBadRequest:
            pass
        await welcome(callback.message.chat.id, language, callback.message)

    @router.callback_query(F.data.startswith(PLATFORM))
    async def new_post_choice(callback: CallbackQuery) -> None:
        """New post, step 1: platform -> ask photo or video. Step 2: photo/video -> the format is set
        and the assistant asks about the content."""
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg, chat_id = callback.message, callback.message.chat.id
        parts = callback.data.removeprefix(PLATFORM).split(":")
        if parts[0] not in CHOICES:
            await callback.answer()
            return
        await callback.answer()
        language = await conversation.get_language(redis, chat_id)
        platform = PLATFORM_BUTTONS[parts[0]]

        if len(parts) == 1:  # platform chosen: ask photo or video
            kb = InlineKeyboardBuilder()
            kb.button(text=menu.text(language, "photo"), callback_data=f"{PLATFORM}{parts[0]}:photo")
            kb.button(text=menu.text(language, "video"), callback_data=f"{PLATFORM}{parts[0]}:video")
            kb.adjust(2)
            await msg.edit_text(f"{msg.text}\n👉 {platform}\n\n{menu.text(language, 'ask_type')}",
                                reply_markup=kb.as_markup())
            return

        video = parts[1] == "video"
        preset = PRESETS[CHOICES[parts[0]][1 if video else 0]]
        # Photo or video: the user picks the size, and the photo is made in it (nothing is cut off).
        usual = preset.resolution
        kb = InlineKeyboardBuilder()
        for key, (label, resolution) in VIDEO_SIZES.items():
            star = " ⭐" if resolution == usual else ""
            kb.button(text=f"{label}{star}", callback_data=f"{NEW_SIZE}{parts[0]}:{'v' if video else 'p'}:{key}")
        kb.adjust(3, 2)
        await msg.edit_text(f"{msg.text}\n👉 {menu.text(language, 'video' if video else 'photo')}\n\n"
                            f"{menu.text(language, 'video_size', platform=preset.label)}",
                            reply_markup=kb.as_markup())

    @router.callback_query(F.data.startswith(NEW_SIZE))
    async def new_post_size(callback: CallbackQuery) -> None:
        """New post: the size is chosen (photo or video); then the topic, style and mood questions."""
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg, chat_id = callback.message, callback.message.chat.id
        platform_code, kind, key = (callback.data.removeprefix(NEW_SIZE).split(":") + ["", ""])[:3]
        if platform_code not in CHOICES or kind not in ("p", "v") or key not in VIDEO_SIZES:
            await callback.answer()
            return
        await callback.answer()
        language = await conversation.get_language(redis, chat_id)
        label, resolution = VIDEO_SIZES[key]
        try:
            await msg.edit_text(f"{msg.text}\n👉 {label} · {resolution.split(' ')[0].replace('x', '×')}")
        except TelegramBadRequest:
            pass
        if kind == "v":  # a video: described once, then a length, a storyboard to approve, clip by clip
            await conversation.reset(redis, chat_id)
            await videos.start(chat_id, language, CHOICES[platform_code][1], resolution)
            return
        await start_questions(chat_id, language, platform_code, video=False, resolution=resolution)

    async def start_questions(chat_id: int, language: str | None, platform_code: str, video: bool,
                              resolution: str | None = None) -> None:
        """The format (and video size) are set: start the topic, style and mood buttons."""
        platform = PLATFORM_BUTTONS[platform_code]
        preset = PRESETS[CHOICES[platform_code][1 if video else 0]]
        await conversation.reset(redis, chat_id)
        await conversation.set_size(redis, chat_id, resolution)
        brief = [{"key": "format", "label": menu.text(language, "format"), "value": preset.label}]
        if resolution:
            brief.append({"key": "size", "label": "📐", "value": size_label(resolution)})
        await conversation.save_brief(redis, chat_id, brief)
        await conversation.save_history(redis, chat_id, [
            {"role": "user", "text": f"I chose {platform.split(' ', 1)[1]}, "
                                     f"{'a video (the photo first, then it comes to life)' if video else 'a photo'}."}])
        # The next questions are always the same, so they're asked with buttons, without the AI.
        await ask_step(chat_id, language, {"step": 0, "video": video})

    async def ask_step(chat_id: int, language: str | None, state: dict) -> None:
        """Ask the wizard's current question (topic, style, mood), or the final "Create?"."""
        texts = menu.wizard(language)
        brief = await conversation.get_brief(redis, chat_id)
        kb = InlineKeyboardBuilder()
        if state["step"] < len(menu.WIZARD_STEPS):
            _, question, options = texts[menu.WIZARD_STEPS[state["step"]]]
            if state["step"] == 0 and state.get("video"):
                question = f"{question}\n{texts['video_note']}"
            for i, option in enumerate(options):
                kb.button(text=option, callback_data=f"{WIZ}{i}")
            kb.adjust(2)
        else:
            # Anything typed now is an addition, handled by the AI; or they just create it.
            question = texts["confirm"]
            kb.button(text=texts["create"], callback_data=f"{WIZ}create")
        sent = await bot.send_message(chat_id, question + _card(brief), reply_markup=kb.as_markup())
        await conversation.save_wizard(redis, chat_id, {**state, "message_id": sent.message_id})
        history = await conversation.get_history(redis, chat_id)
        history.append({"role": "model", "text": question, "action": "chat"})
        await conversation.save_history(redis, chat_id, history)

    @router.callback_query(F.data.startswith(WIZ))
    async def wizard_choice(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg, chat_id = callback.message, callback.message.chat.id
        state = await conversation.get_wizard(redis, chat_id)
        if not state or state.get("message_id") != msg.message_id:
            await callback.answer("This choice is outdated. Just type your answer.", show_alert=True)
            return
        await callback.answer()
        language = await conversation.get_language(redis, chat_id)
        texts = menu.wizard(language)
        picked = callback.data.removeprefix(WIZ)

        if picked in ("create", "change"):
            choice = texts[picked]
            try:
                await msg.edit_text(f"{msg.text}\n\n👉 {choice}")
            except TelegramBadRequest:
                pass
            await conversation.clear_wizard(redis, chat_id)
            if picked == "create":  # the AI writes the image prompt and caption from the choices, and creates
                await handle(chat_id, choice, msg)
            else:  # the user types what to change; the AI takes it from there
                await bot.send_message(chat_id, texts["write_change"])
                history = await conversation.get_history(redis, chat_id)
                history += [{"role": "user", "text": choice},
                            {"role": "model", "text": texts["write_change"], "action": "chat"}]
                await conversation.save_history(redis, chat_id, history)
            return

        step = menu.WIZARD_STEPS[state["step"]]
        label, _, options = texts[step]
        i = int(picked)
        if i >= len(options):
            return
        choice = options[i]
        try:  # show what was chosen, remove the buttons
            await msg.edit_text(f"{msg.text}\n\n👉 {choice}")
        except TelegramBadRequest:
            pass
        brief = [b for b in await conversation.get_brief(redis, chat_id) if b["key"] != step]
        brief.append({"key": step, "label": label, "value": choice.split(" ", 1)[1]})
        await conversation.save_brief(redis, chat_id, [next(b for b in brief if b["key"] == k)
                                                       for k in assistant.BRIEF_KEYS if any(b["key"] == k for b in brief)])
        history = await conversation.get_history(redis, chat_id)
        history.append({"role": "user", "text": choice})
        await conversation.save_history(redis, chat_id, history)
        if step == "subject":  # the topic is set: the questions (built-in ones taking turns with the AI's)
            await conversation.clear_wizard(redis, chat_id)
            await questions.start(chat_id, "photo", language, choice.split(" ", 1)[-1])
            return
        await ask_step(chat_id, language, {"step": state["step"] + 1, "video": state.get("video")})

    async def subject_typed(chat_id: int, text: str) -> None:
        """The user typed their own topic instead of tapping one: the questions start."""
        language = await conversation.get_language(redis, chat_id)
        label = menu.wizard(language)["subject"][0]
        brief = [b for b in await conversation.get_brief(redis, chat_id) if b["key"] != "subject"]
        brief.append({"key": "subject", "label": label, "value": text[:200]})
        await conversation.save_brief(redis, chat_id, brief)
        history = await conversation.get_history(redis, chat_id)
        history.append({"role": "user", "text": text})
        await conversation.save_history(redis, chat_id, history)
        await conversation.clear_wizard(redis, chat_id)
        await questions.start(chat_id, "photo", language, text)

    async def photo_questions_done(chat_id: int, s: dict, reply_to: Message) -> None:
        """The photo questions are answered (or Enough): the AI writes the photo from the topic and answers."""
        style = interview.style_of(s["answers"], "photo")
        details = interview.summary(s["answers"])
        lines = ([f"- Style: {style}"] if style else []) + ([details] if details else [])
        history = await conversation.get_history(redis, chat_id)
        if lines:
            history.append({"role": "user", "text": "My answers to the questions:\n" + "\n".join(lines)})
            await conversation.save_history(redis, chat_id, history)  # handle() then adds the Create message
        language = await conversation.get_language(redis, chat_id)
        await handle(chat_id, menu.wizard(language)["create"], reply_to)

    questions.handlers["photo"] = photo_questions_done

    @router.message(F.photo | F.document)
    async def photo_uploaded(message: Message) -> None:
        """The user sent their own photo (or an image as a file): ask where it will go, then what to do with
        it. Any other file is refused politely."""
        if not allowed(message.from_user and message.from_user.id):
            await message.answer(f"Sorry, this bot is private. Your ID: {message.from_user.id}")
            return
        chat_id = message.chat.id
        if message.photo:
            photo, suffix = message.photo[-1], ".jpg"  # the largest size Telegram has
        else:
            doc = message.document
            suffix = IMAGE_TYPES.get(doc.mime_type or "")
            if not suffix or (doc.file_size or 0) > MAX_UPLOAD_BYTES:
                await refuse(message)
                return
            photo = doc
        raw = cfg.output_dir / f"upload_{chat_id}_{photo.file_unique_id}{suffix}"
        await bot.download(photo, destination=raw)
        await fresh_start(chat_id)  # a new photo: everything starts from scratch, about this photo
        start_scan(chat_id, raw)  # meanwhile the user answers the buttons below
        language = await conversation.get_language(redis, chat_id)
        kb = InlineKeyboardBuilder()
        for code, button in PLATFORM_BUTTONS.items():
            kb.button(text=button, callback_data=f"{UPLOAD}{code}")
        kb.adjust(3)
        sent = await message.reply(menu.text(language, "ask_platform"), reply_markup=kb.as_markup())
        await conversation.save_upload(redis, chat_id, {"raw": str(raw), "message_id": sent.message_id})
        log.info("Chat %s sent a photo: %s", chat_id, raw.name)

    @router.callback_query(F.data.startswith(UPLOAD))
    async def upload_choice(callback: CallbackQuery) -> None:
        """Uploaded photo, step 1: platform -> ask what to do. Step 2: edit, video or caption -> ask the size.
        Step 3: the size -> the photo is cropped to it and the action starts."""
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg, chat_id = callback.message, callback.message.chat.id
        parts = callback.data.removeprefix(UPLOAD).split(":")
        upload = await conversation.get_upload(redis, chat_id)
        language = await conversation.get_language(redis, chat_id)
        if parts[0] not in CHOICES or not upload or upload.get("message_id") != msg.message_id \
                or not Path(upload["raw"]).exists():
            await callback.answer(menu.text(language, "photo_gone"), show_alert=True)
            return
        await callback.answer()
        platform = PLATFORM_BUTTONS[parts[0]]

        if len(parts) == 1:  # platform chosen: ask what to do with the photo
            kb = InlineKeyboardBuilder()
            for action in UPLOAD_ACTIONS:
                kb.button(text=menu.text(language, f"act_{action}"), callback_data=f"{UPLOAD}{parts[0]}:{action}")
            kb.adjust(1)
            await msg.edit_text(f"{msg.text}\n👉 {platform}\n\n{menu.text(language, 'ask_action')}",
                                reply_markup=kb.as_markup())
            return

        action = parts[1]
        if action not in UPLOAD_ACTIONS:
            return
        raw = Path(upload["raw"])
        if len(parts) == 2:  # the action is chosen: the user picks the size (⭐ = closest to the photo)
            closest = nearest_size(*await asyncio.to_thread(image_gen.image_size, raw))
            kb = InlineKeyboardBuilder()
            for key, (label, resolution) in VIDEO_SIZES.items():
                kb.button(text=f"{label}{' ⭐' if resolution == closest else ''}",
                          callback_data=f"{UPLOAD}{parts[0]}:{action}:{key}")
            kb.adjust(3, 2)
            await msg.edit_text(f"{msg.text}\n👉 {menu.text(language, f'act_{action}')}\n\n"
                                f"{menu.text(language, 'upload_size')}", reply_markup=kb.as_markup())
            return
        if parts[2] not in VIDEO_SIZES:
            return
        label, resolution = VIDEO_SIZES[parts[2]]
        try:  # show the choice, remove the buttons
            await msg.edit_text(f"{msg.text}\n👉 {label} · {resolution.split(' ')[0].replace('x', '×')}")
        except TelegramBadRequest:
            pass
        video = action == "video"
        preset = PRESETS[CHOICES[parts[0]][1 if video else 0]]
        # The photo, cropped from the center to the chosen size; it becomes the "last post", so edits and
        # videos work as usual.
        path = await asyncio.to_thread(image_gen.prepare_upload, cfg, raw, resolution, preset.key)
        scan = asyncio.create_task(scanned(chat_id, raw, path)) if video else None
        post = {"id": path.stem, "idea": "the user's own photo", "preset": preset.key, "image_prompt": "",
                "caption": "", "image_path": str(path), "uploaded": True, "resolution": resolution, "fresh": True,
                # a video starts asking at once: the scan finishes while the user answers the questions
                "description": "" if video else await scanned(chat_id, raw, path),
                "brief": [{"key": "format", "label": menu.text(language, "format"), "value": preset.label}]}
        await conversation.reset(redis, chat_id)

        if action == "caption":
            status = await bot.send_message(chat_id, menu.text(language, "writing_caption"))
            try:
                async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
                    written = await assistant.caption_for_photo(cfg, path, preset.label, language or "English")
            except Exception as exc:
                log.warning("Couldn't caption the uploaded photo: %r", exc)
                await status.edit_text(menu.text(language, "no_caption"))
                await memory.save_last(redis, chat_id, post)
                return
            post.update(image_prompt=written["description"], caption=written["caption"])
            await memory.save_last(redis, chat_id, post)
            try:
                await status.delete()
            except TelegramBadRequest:
                pass
            await bot.send_message(chat_id, written["caption"], reply_markup=menu.keyboard(language, True))
            return

        await memory.save_last(redis, chat_id, post)
        if action == "edit":  # the user types the change; the assistant turns it into an edit job
            question = menu.text(language, "write_edit")
            await bot.send_message(chat_id, question)
            await conversation.save_history(redis, chat_id, [{"role": "model", "text": question, "action": "chat"}])
        else:  # video: a storyboard project whose first frame is this photo
            await videos.start(chat_id, language, preset.key, resolution, first_frame=str(path), scan=scan)

            async def describe_post() -> None:  # the post (for edits later) gets the description when ready
                try:
                    description = await scan
                except Exception:
                    return
                last = await memory.get_last(redis, chat_id)
                if description and last and last.get("id") == post["id"]:
                    await memory.save_last(redis, chat_id, {**last, "description": description})

            asyncio.create_task(describe_post())

    @router.callback_query(F.data.startswith(HISTORY))
    async def history_open(callback: CallbackQuery) -> None:
        """Open an earlier post again: send it back and make it the last post, so it can be edited."""
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        chat_id = callback.message.chat.id
        wanted = callback.data.removeprefix(HISTORY)
        post = next((p for p in await memory.get_posts(redis, chat_id) if p["id"] == wanted), None)
        await callback.answer()
        if not post:
            return
        language = await conversation.get_language(redis, chat_id)
        preset = PRESETS.get(post.get("preset", ""))
        label = f"{preset.label} · {size_label(resolution_of(post))}" if preset else ""
        image = Path(post.get("image_path", ""))
        if post.get("image_path") and image.exists():
            await bot.send_photo(chat_id, FSInputFile(await asyncio.to_thread(preview, image)), caption=label)
        else:
            await bot.send_message(chat_id, f"{label} {menu.text(language, 'file_gone')}")
        if post.get("caption"):
            await bot.send_message(chat_id, post["caption"])
        await memory.save_last(redis, chat_id, post)
        await conversation.reset(redis, chat_id)  # the talk now continues about this post
        await bot.send_message(chat_id, menu.text(language, "reopened"))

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
        pressed = menu.button_pressed(message.text)
        if pressed == "new":
            await new(message)
            return
        if pressed == "language":
            await start(message)
            return
        if pressed == "history":
            await show_history(message)
            return
        words = message.text.split()
        if await conversation.is_waiting_for_language(redis, message.chat.id) and len(words) > 3 \
                and await conversation.get_language(redis, message.chat.id):
            # A sentence, not a language name, and they already have a language: it's a normal message.
            await conversation.stop_waiting_for_language(redis, message.chat.id)
        if await conversation.is_waiting_for_language(redis, message.chat.id):
            # After /start, a typed message is the name of their language (one that has no button).
            language = message.text.strip()[:MAX_LANGUAGE_NAME]
            await conversation.set_language(redis, message.chat.id, language)
            log.info("Chat %s chose the language %r", message.chat.id, language)
            await welcome(message.chat.id, language, message)
            return
        if await questions.on_text(message):  # the answer to an open question
            return
        if await videos.on_text(message):  # a video project was waiting for this (description, length, a change)
            return
        wizard = await conversation.get_wizard(redis, message.chat.id)
        if wizard and wizard.get("step") == 0 and not wizard.get("video"):  # their own topic for a photo
            await subject_typed(message.chat.id, message.text.strip())
            return
        # Typing takes over from the button questions: the AI answers, and old buttons stop working.
        await conversation.clear_wizard(redis, message.chat.id)
        await conversation.clear_video_choice(redis, message.chat.id)
        await adopt_upload(message.chat.id)  # a photo was just sent: what they typed is about it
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
        chat_id = msg.chat.id
        language = await conversation.get_language(redis, chat_id)
        try:  # one tap: remove the button
            await msg.edit_text(f"{msg.text}\n\n👉 {menu.text(language, 'video_ok')}")
        except TelegramBadRequest:
            pass
        # The first frame is confirmed: a storyboard video starts from this photo (the bot asks the length).
        await conversation.clear_video_choice(redis, chat_id)
        await conversation.reset(redis, chat_id)
        await videos.start(chat_id, language, _video_preset(last.get("preset", "")), resolution_of(last),
                           idea=last.get("idea") or last.get("image_prompt", ""), first_frame=last["image_path"],
                           photo=last.get("description") or last.get("image_prompt", "").split(" | edited:")[0])

    @router.callback_query(F.data.startswith(REMAKE))
    async def remake_in_size(callback: CallbackQuery) -> None:
        """A size button under the first frame: make the photo again in that size (nothing is cut off)."""
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        msg, chat_id = callback.message, callback.message.chat.id
        key, _, stem = callback.data.removeprefix(REMAKE).partition(":")
        last = await memory.get_last(redis, chat_id)
        if key not in VIDEO_SIZES or not last or not Path(last.get("image_path", "")).stem.startswith(stem):
            await callback.answer("This button is for an older photo.", show_alert=True)
            return
        label, resolution = VIDEO_SIZES[key]
        if resolution == resolution_of(last):
            await callback.answer(f"The photo is already {size_label(resolution)}.", show_alert=True)
            return
        if not last.get("image_prompt"):  # the user's own photo: there's no description to make it again from
            language = await conversation.get_language(redis, chat_id)
            await callback.answer(menu.text(language, "own_photo_size"), show_alert=True)
            return
        await callback.answer()
        language = await conversation.get_language(redis, chat_id)
        try:
            await msg.edit_text(f"{msg.text}\n\n👉 {label} · {resolution.split(' ')[0].replace('x', '×')}")
        except TelegramBadRequest:
            pass
        await conversation.clear_video_choice(redis, chat_id)
        await conversation.set_size(redis, chat_id, resolution)
        preset = PRESETS.get(last["preset"]) or PRESETS[DEFAULT_PRESET]
        status = await bot.send_message(chat_id, f"⏳ {preset.label}: {menu.text(language, 'remaking')}")
        await jobs.enqueue(redis, {
            "chat_id": chat_id,
            "status_message_id": status.message_id,
            "idea": last.get("idea", ""),
            "brief": last.get("brief", []),
            "preset": preset.key,
            "resolution": resolution,
            "plan": {"image_prompt": last["image_prompt"], "caption": last.get("caption", ""), "hashtags": [],
                     "video_prompt": last.get("video_prompt", "")},
        })
        log.info("Remaking the photo for chat %s in %s", chat_id, resolution)
    async def current_video_choice(callback: CallbackQuery) -> tuple[dict, dict] | None:
        """The video questions' state and the last post, if this button belongs to them; else None."""
        chat_id = callback.message.chat.id
        choice = await conversation.get_video_choice(redis, chat_id)
        last = await memory.get_last(redis, chat_id)
        if not choice or choice.get("message_id") != callback.message.message_id or not last \
                or Path(last.get("image_path", "")).stem != choice.get("stem"):
            await callback.answer("This choice is outdated. Just type your answer.", show_alert=True)
            return None
        return choice, last

    @router.callback_query(F.data.startswith(VIDEO_LEN))
    async def video_length(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        found = await current_video_choice(callback)
        if not found:
            return
        choice, _ = found
        await callback.answer()
        msg, chat_id = callback.message, callback.message.chat.id
        language = await conversation.get_language(redis, chat_id)
        five = callback.data.removeprefix(VIDEO_LEN) == "5"
        picked = menu.text(language, "len_5" if five else "len_3")
        try:
            await msg.edit_text(f"{msg.text}\n\n👉 {picked}")
        except TelegramBadRequest:
            pass
        question = menu.text(language, "video_more")
        kb = InlineKeyboardBuilder()
        kb.button(text=menu.text(language, "video_create"), callback_data=VIDEO_GO)
        sent = await bot.send_message(chat_id, question, reply_markup=kb.as_markup())
        await conversation.save_video_choice(redis, chat_id, {**choice, "seconds": 5.0 if five else 3.0,
                                                              "message_id": sent.message_id})
        history = await conversation.get_history(redis, chat_id)
        history += [{"role": "user", "text": f"{picked} ({5 if five else 3} s)"},
                    {"role": "model", "text": question, "action": "chat"}]
        await conversation.save_history(redis, chat_id, history)

    @router.callback_query(F.data == VIDEO_GO)
    async def video_go(callback: CallbackQuery) -> None:
        if not allowed(callback.from_user.id):
            await callback.answer("This bot is private.", show_alert=True)
            return
        found = await current_video_choice(callback)
        if not found:
            return
        choice, last = found
        await callback.answer()
        msg, chat_id = callback.message, callback.message.chat.id
        language = await conversation.get_language(redis, chat_id)
        try:
            await msg.edit_text(f"{msg.text}\n\n👉 {menu.text(language, 'video_create')}")
        except TelegramBadRequest:
            pass
        await conversation.clear_video_choice(redis, chat_id)
        await conversation.reset(redis, chat_id)
        # The motion the assistant planned with the post (or a gentle default), at the chosen length.
        await queue_video(chat_id, last, {"video_prompt": "", "video_seconds": choice.get("seconds", 3.0)})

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

    async def refuse(message: Message) -> None:
        """Only photos are allowed: anything else is not downloaded, and the user is told so."""
        language = await conversation.get_language(redis, message.chat.id)
        log.info("Chat %s sent something that isn't allowed (%s): not downloaded", message.chat.id,
                 message.document.mime_type if message.document else message.content_type)
        await message.reply(menu.text(language, "only_photos"))

    @router.message()  # registered last: anything no handler above took (video, voice, sticker, audio…)
    async def anything_else(message: Message) -> None:
        if not allowed(message.from_user and message.from_user.id):
            return
        await refuse(message)

    return router
