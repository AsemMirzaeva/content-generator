"""Questions before a photo or video is made: 10 built-in questions (no AI, no tokens) taking turns with up to
10 questions an AI writes about this topic or photo.

    the user names the topic -> bot question 1 -> AI question 1 -> bot question 2 -> AI question 2 -> ...

While the user answers a built-in question, the AI writes its next question (knowing all answers so far, and
what's in the user's photo once the photo scan is done). If its question isn't ready when it's its turn, the
next built-in question comes instead, so nobody waits; when only AI questions are left, the bot waits for one
(at most WAIT_AI seconds). Every question has answer buttons, Skip and Enough; a typed message is an answer too.
After the last question (or Enough), the handler for the kind ("photo" or "video") gets the answers.
"""

import asyncio
import json
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from redis.asyncio import Redis

from app import assistant, project
from app.config import Config

log = logging.getLogger(__name__)

KEY = "contentgenerator:interview:{chat_id}"
KEEP_SECONDS = 2 * 24 * 3600
PREFIX = "iv:"
SKIP, ENOUGH = 98, 99
AI_MAX = 10  # AI questions at most (plus the 10 built-in ones)
WAIT_AI = 30  # seconds the bot waits for an AI question when no built-in one is left
SCAN_WAIT = 90  # seconds an AI question waits for the photo scan

LANGS = ("English", "Russian", "Uzbek")


def _o(en: str, ru: str, uz: str) -> tuple[str, str, str]:
    return en, ru, uz


# Each built-in question: (topic in English for the AI's prompt, the question in en/ru/uz, options as
# (English, Russian, Uzbek); the English one goes into the prompt whatever the user's language).
QUESTIONS: dict[str, tuple[str, tuple[str, str, str], list[tuple[str, str, str]]]] = {
    "style": ("Style", ("Which style?", "Какой стиль?", "Qaysi uslub?"), [
        _o("Realistic photo", "Реалистичное фото", "Real rasm"),
        _o("Cinematic", "Кинематографично", "Kinematografik"),
        _o("Illustration", "Иллюстрация", "Illyustratsiya"),
        _o("Minimalist", "Минимализм", "Minimalizm"),
        _o("3D render", "3D-рендер", "3D render")]),
    "time": ("Time of day", ("What time of day?", "Время суток?", "Kunning qaysi vaqti?"), [
        _o("Morning", "Утро", "Ertalab"), _o("Day", "День", "Kunduzi"),
        _o("Golden hour", "Золотой час", "Oltin soat"), _o("Night", "Ночь", "Kechasi")]),
    "weather": ("Weather", ("What weather?", "Какая погода?", "Ob-havo qanday?"), [
        _o("Clear", "Ясно", "Ochiq"), _o("Cloudy", "Облачно", "Bulutli"), _o("Rain", "Дождь", "Yomg'ir"),
        _o("Snow", "Снег", "Qor"), _o("Fog", "Туман", "Tuman")]),
    "colors": ("Main colors", ("Which main colours?", "Какие основные цвета?", "Asosiy ranglar qanday?"), [
        _o("Warm", "Тёплые", "Iliq"), _o("Cool", "Холодные", "Sovuq"),
        _o("Bright and colorful", "Яркие и пёстрые", "Yorqin va rang-barang"),
        _o("Muted", "Приглушённые", "Xira, yumshoq"), _o("Black and white", "Чёрно-белые", "Oq-qora")]),
    "mood": ("Mood", ("What mood?", "Какое настроение?", "Kayfiyat qanday?"), [
        _o("Calm and cozy", "Спокойное и уютное", "Sokin va shinam"), _o("Joyful", "Радостное", "Quvnoq"),
        _o("Dramatic", "Драматичное", "Dramatik"), _o("Mysterious", "Загадочное", "Sirli")]),
    "people": ("Other people or animals in the scene",
               ("Other people or animals in the scene?", "Другие люди или животные в кадре?",
                "Sahnada boshqa odamlar yoki hayvonlar bo'lsinmi?"), [
        _o("None", "Нет", "Yo'q"), _o("A few in the distance", "Несколько вдалеке", "Uzoqda bir nechta"),
        _o("A busy crowd", "Много людей", "Gavjum olomon")]),
    # videos
    "speed": ("Speed of motion", ("How fast should things move?", "Скорость движения?", "Harakat tezligi qanday?"), [
        _o("Slow and smooth", "Медленно и плавно", "Sekin va silliq"), _o("Normal", "Обычно", "Oddiy"),
        _o("Fast and lively", "Быстро и живо", "Tez va jonli")]),
    "camera": ("Camera", ("What should the camera do?", "Что делает камера?", "Kamera qanday harakatlansin?"), [
        _o("Stays still", "Неподвижна", "Qimirlamasin"),
        _o("Slowly moves closer", "Медленно приближается", "Asta yaqinlashsin"),
        _o("Slowly moves back", "Медленно отдаляется", "Asta uzoqlashsin"),
        _o("Moves alongside the subject", "Движется рядом", "Yonma-yon harakatlansin")]),
    "action": ("How much happens", ("How much should happen?", "Сколько всего происходит?", "Qancha voqea bo'lsin?"), [
        _o("Small subtle movement", "Лёгкое движение", "Kichik nozik harakat"),
        _o("One clear action", "Одно чёткое действие", "Bitta aniq harakat"),
        _o("Several actions", "Несколько действий", "Bir nechta harakat")]),
    "ending": ("The video must end with", ("How should the video end?", "Как закончится видео?",
                                            "Video qanday tugasin?"), [
        _o("The same action continues", "Действие продолжается", "Harakat davom etsin"),
        _o("The subject stops and looks at the camera", "Герой останавливается и смотрит в камеру",
           "Qahramon to'xtab kameraga qarasin"),
        _o("The subject leaves the frame", "Герой уходит из кадра", "Qahramon kadrdan chiqib ketsin"),
        _o("A slow fade to dark", "Плавное затемнение", "Asta qorong'ilashsin")]),
    # photos
    "framing": ("Framing", ("How close?", "Какой план?", "Kadr qanday bo'lsin?"), [
        _o("Close-up", "Крупный план", "Yaqin plan"), _o("Medium shot", "Средний план", "O'rta plan"),
        _o("Wide shot", "Общий план", "Umumiy plan")]),
    "background": ("Background", ("What background?", "Какой фон?", "Fon qanday bo'lsin?"), [
        _o("Simple and clean", "Простой и чистый", "Oddiy va toza"), _o("Detailed", "Детальный", "Batafsil"),
        _o("Softly blurred", "Размытый", "Xira (bokeh)")]),
    "light": ("Lighting", ("What lighting?", "Какой свет?", "Yorug'lik qanday?"), [
        _o("Soft natural light", "Мягкий естественный", "Yumshoq tabiiy"),
        _o("Bright sunlight", "Яркое солнце", "Yorqin quyosh"),
        _o("Dramatic light", "Драматичный", "Dramatik"), _o("Studio light", "Студийный", "Studiya")]),
    "text_space": ("Empty space for text", ("Leave empty space for text?", "Оставить место для текста?",
                                            "Matn uchun bo'sh joy qoldiraymi?"), [
        _o("Yes, leave empty space for text", "Да, оставить место", "Ha, joy qoldiring"),
        _o("No", "Нет", "Yo'q")]),
}
COMMON = ["style", "time", "weather", "colors", "mood", "people"]
KINDS = {"video": COMMON + ["speed", "camera", "action", "ending"],
         "photo": COMMON + ["framing", "background", "light", "text_space"]}
KEEP = _o("Keep as in my photo", "Как на моём фото", "Rasmimdagidek qolsin")  # first option, with a photo
KEEPABLE = {"time", "weather", "colors", "people"}
LOOK = ("time", "weather", "colors")  # with a photo, these change the photo itself before the video

TEXTS = {
    "English": {"intro": "💬 A few quick questions so I can make it just right. Tap an answer, type your own, "
                         "or tap ✅ Enough to start.",
                "q": "❓ {n}. {question}", "skip": "⏭ Skip", "enough": "✅ Enough, start",
                "done": "👍 Thanks, that's everything I need."},
    "Russian": {"intro": "💬 Несколько быстрых вопросов, чтобы всё получилось как надо. Нажмите ответ, напишите "
                         "свой или нажмите ✅ Хватит, чтобы начать.",
                "q": "❓ {n}. {question}", "skip": "⏭ Пропустить", "enough": "✅ Хватит, начинай",
                "done": "👍 Спасибо, этого достаточно."},
    "Uzbek": {"intro": "💬 Hammasi to'g'ri chiqishi uchun bir nechta tezkor savol. Javobni bosing, o'zingiz "
                       "yozing yoki boshlash uchun ✅ Yetarli tugmasini bosing.",
              "q": "❓ {n}. {question}", "skip": "⏭ O'tkazib yuborish", "enough": "✅ Yetarli, boshla",
              "done": "👍 Rahmat, shu yetarli."},
}


def _li(language: str | None) -> int:
    return LANGS.index(language) if language in LANGS else 0


def _t(language: str | None, key: str, **values: Any) -> str:
    return TEXTS.get(language or "", TEXTS["English"])[key].format(**values)


def builtin(key: str, s: dict[str, Any]) -> dict[str, Any]:
    """A built-in question for this interview: its text and options in the user's language, and each
    option's English meaning (None = keep as in the photo)."""
    topic, question, options = QUESTIONS[key]
    li = _li(s["language"])
    labels, meanings = [o[li] for o in options], [o[0] for o in options]
    if key == "style" and s["kind"] == "video":  # the video styles the projects know
        keys = [k for k in project.STYLES if k != "photo" or s["has_photo"]]
        labels = [project.style_label(k, s["language"]) for k in keys]
        meanings = keys
    elif s["has_photo"] and key in KEEPABLE:
        labels, meanings = [KEEP[li]] + labels, [None] + meanings
    return {"source": "bot", "key": key, "topic": topic, "q": question[li], "options": labels,
            "meanings": meanings}


def summary(answers: list[dict[str, Any]]) -> str:
    """The answers as lines for the AI that writes the photo or the video plan (English topics for the
    built-in ones). Skipped and "keep as in my photo" answers are left out; the style is passed separately."""
    lines = []
    for a in answers:
        if a.get("a") is None or a.get("key") == "style":
            continue
        if a["source"] == "bot":
            value = a["a"] if a.get("typed") else a.get("meaning")
            if value is not None:
                lines.append(f"- {a['topic']}: {value}")
        else:
            lines.append(f"- {a['q']} -> {a['a']}")
    return "\n".join(lines)


def look_change(answers: list[dict[str, Any]]) -> str:
    """With a photo: the time of day, weather and colours the user chose instead of "keep as in my photo",
    as an English instruction for the photo editor ("" = keep the photo as it is)."""
    changes = [f"{a['topic'].lower()}: {a['a'] if a.get('typed') else a['meaning']}" for a in answers
               if a.get("key") in LOOK and a.get("a") is not None and (a.get("typed") or a.get("meaning"))]
    return ("Change the scene to " + "; ".join(changes) + ".") if changes else ""


def style_of(answers: list[dict[str, Any]], kind: str) -> str:
    """The chosen style: for a video, the project's style description (by its key); typed = as typed."""
    for a in answers:
        if a.get("key") == "style" and a.get("a") is not None:
            if a.get("typed"):
                return a["a"]
            if kind == "video" and a.get("meaning") in project.STYLES:
                return project.STYLES[a["meaning"]][0]
            return a.get("meaning") or ""
    return ""


Handler = Callable[[int, dict[str, Any], Message], Awaitable[None]]


class Interview:
    def __init__(self, bot: Bot, redis: Redis, cfg: Config) -> None:
        self.bot, self.redis, self.cfg = bot, redis, cfg
        self.handlers: dict[str, Handler] = {}
        self.writing: dict[int, asyncio.Task] = {}  # chat -> the AI writing its next question
        self.scans: dict[int, asyncio.Task] = {}  # chat -> the photo scan the AI questions wait for
        self.locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.router = Router()
        self.router.callback_query.register(self.button, F.data.startswith(PREFIX))

    # ---- state ----------------------------------------------------------------------------------------------

    async def _load(self, chat_id: int) -> dict[str, Any] | None:
        raw = await self.redis.get(KEY.format(chat_id=chat_id))
        return json.loads(raw) if raw else None

    async def _save(self, chat_id: int, s: dict[str, Any]) -> None:
        await self.redis.set(KEY.format(chat_id=chat_id), json.dumps(s, ensure_ascii=False), ex=KEEP_SECONDS)

    async def active(self, chat_id: int) -> bool:
        return bool(await self.redis.exists(KEY.format(chat_id=chat_id)))

    async def clear(self, chat_id: int) -> None:
        await self.redis.delete(KEY.format(chat_id=chat_id))
        self._stop_writing(chat_id)
        self.scans.pop(chat_id, None)

    def _stop_writing(self, chat_id: int) -> None:
        task = self.writing.pop(chat_id, None)
        if task and not task.done():
            task.cancel()

    # ---- the flow -------------------------------------------------------------------------------------------

    async def start(self, chat_id: int, kind: str, language: str | None, idea: str, ref: str = "",
                    has_photo: bool = False, photo: str = "", scan: asyncio.Task | None = None) -> None:
        """Start the questions for a photo or a video about `idea`. ref: the video project's id. photo: what's
        in the user's photo, if known; scan: the photo scan still running, which the AI questions wait for."""
        await self.clear(chat_id)
        if scan is not None:
            self.scans[chat_id] = scan
        s = {"kind": kind, "language": language or "", "idea": idea[:1500], "ref": ref, "has_photo": has_photo,
             "photo": photo[:1500], "builtin": KINDS[kind], "bi": 0, "answers": [], "cur": None, "turn": "bot",
             "ai": None, "ai_count": 0, "ai_done": False, "waiting": False, "n": 0}
        await self._save(chat_id, s)
        log.info("Chat %s: questions for a %s about %r", chat_id, kind, idea[:80])
        await self.bot.send_message(chat_id, _t(language, "intro"))
        await self._next(chat_id)

    async def _next(self, chat_id: int, reply_to: Message | None = None) -> None:
        """Ask the next question (built-in or AI, taking turns), wait for the AI, or finish."""
        async with self.locks[chat_id]:
            s = await self._load(chat_id)
            if not s or s["cur"] or s["waiting"]:
                return
            builtin_left = s["bi"] < len(s["builtin"])
            ai_left = not s["ai_done"] and s["ai_count"] < AI_MAX
            if s["ai"] and (s["turn"] == "ai" or not builtin_left):
                q, s["ai"], s["turn"] = s["ai"], None, "bot"
                s["ai_count"] += 1
            elif builtin_left:
                q = builtin(s["builtin"][s["bi"]], s)
                s["bi"] += 1
                s["turn"] = "ai"
            elif ai_left:  # only AI questions left: wait for the next one
                s["waiting"] = True
                await self._save(chat_id, s)
                self._write(chat_id)
                asyncio.create_task(self._give_up(chat_id))
                await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
                return
            else:
                q = None
            if q is None:
                finished = s
            else:
                finished = None
                s["n"] += 1
                rows = [[InlineKeyboardButton(text=o, callback_data=f"{PREFIX}{s['n']}:{i}")]
                        for i, o in enumerate(q["options"])]
                rows.append([InlineKeyboardButton(text=_t(s["language"], "skip"),
                                                  callback_data=f"{PREFIX}{s['n']}:{SKIP}"),
                             InlineKeyboardButton(text=_t(s["language"], "enough"),
                                                  callback_data=f"{PREFIX}{s['n']}:{ENOUGH}")])
                await self.bot.send_message(chat_id, _t(s["language"], "q", n=s["n"], question=q["q"]),
                                            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
                s["cur"] = q
                await self._save(chat_id, s)
                if q["source"] == "bot" and ai_left and not s["ai"]:
                    self._write(chat_id)  # the AI writes its question while the user answers this one
        if finished:
            await self._finish(chat_id, finished, reply_to)

    def _write(self, chat_id: int) -> None:
        task = self.writing.get(chat_id)
        if not task or task.done():
            self.writing[chat_id] = asyncio.create_task(self._ai_question(chat_id))

    async def _ai_question(self, chat_id: int) -> None:
        s = await self._load(chat_id)
        if not s:
            return
        photo = s["photo"]
        scan = self.scans.get(chat_id)
        if s["has_photo"] and not photo and scan is not None:
            try:
                photo = await asyncio.wait_for(asyncio.shield(scan), SCAN_WAIT) or ""
            except Exception as exc:  # no description: the AI asks about the topic alone
                log.warning("Questions: no photo description (%r)", exc)
        asked = [{"q": a["q"], "a": a.get("a") or "(skipped)"} for a in s["answers"]]
        if s["cur"]:
            asked.append({"q": s["cur"]["q"], "a": "(not answered yet)"})
        upcoming = [builtin(k, s)["q"] for k in s["builtin"][s["bi"]:]]
        try:
            q = await assistant.interview_question(self.cfg, s["kind"], s["language"] or "English", s["idea"],
                                                   photo, asked, upcoming)
        except Exception as exc:
            log.warning("Questions: the AI couldn't write one (%r)", exc)
            q = None
        async with self.locks[chat_id]:
            now = await self._load(chat_id)
            if not now:
                return
            if photo and not now["photo"]:
                now["photo"] = photo[:1500]
            if q is None:
                now["ai_done"] = True
            else:
                now["ai"] = {"source": "ai", "key": "", "topic": "", "q": q["q"], "options": q["options"],
                             "meanings": q["options"]}
                log.info("Chat %s: AI question ready: %r", chat_id, q["q"])
            was_waiting, now["waiting"] = now["waiting"], False
            await self._save(chat_id, now)
        if was_waiting:
            await self._next(chat_id)

    async def _give_up(self, chat_id: int) -> None:
        """The AI took too long while the user waits: no more AI questions."""
        await asyncio.sleep(WAIT_AI)
        async with self.locks[chat_id]:
            s = await self._load(chat_id)
            if not s or not s["waiting"]:
                return
            s["waiting"], s["ai_done"] = False, True
            await self._save(chat_id, s)
        self._stop_writing(chat_id)
        log.info("Chat %s: stopped waiting for an AI question", chat_id)
        await self._next(chat_id)

    async def _answer(self, chat_id: int, n: int, choice: int | None, typed: str, reply_to: Message) -> bool:
        """Record the answer to question n (an option, Skip, Enough, or typed text). False if n isn't the
        question being asked."""
        async with self.locks[chat_id]:
            s = await self._load(chat_id)
            if not s or not s["cur"] or s["n"] != n:
                return False
            q, enough = s["cur"], choice == ENOUGH
            entry = {"source": q["source"], "key": q["key"], "topic": q["topic"], "q": q["q"], "a": None}
            if typed:
                entry.update(a=typed[:300], typed=True, meaning=typed[:300])
            elif choice is not None and choice < len(q["options"]):
                entry.update(a=q["options"][choice], meaning=q["meanings"][choice])
            if not enough:
                s["answers"].append(entry)
                log.info("Chat %s question %s: %r -> %r", chat_id, n, q["q"], entry["a"])
            s["cur"] = None
            await self._save(chat_id, s)
        if enough:
            await self._finish(chat_id, s, reply_to)
        else:
            await self._next(chat_id, reply_to)
        return True

    async def _finish(self, chat_id: int, s: dict[str, Any], reply_to: Message | None) -> None:
        await self.clear(chat_id)
        log.info("Chat %s: questions done (%s answers)", chat_id, len(s["answers"]))
        sent = await self.bot.send_message(chat_id, _t(s["language"], "done"))
        handler = self.handlers.get(s["kind"])
        if handler:
            await handler(chat_id, s, reply_to or sent)

    # ---- Telegram ---------------------------------------------------------------------------------------------

    async def on_text(self, message: Message) -> bool:
        """A typed message while a question is open is its answer. False if no question is open."""
        s = await self._load(message.chat.id)
        if not s:
            return False
        if s["cur"]:
            await self._answer(message.chat.id, s["n"], None, message.text.strip(), message)
        return True  # while waiting for an AI question, a typed message is ignored rather than sent elsewhere

    async def button(self, callback: CallbackQuery) -> None:
        parts = callback.data.removeprefix(PREFIX).split(":")
        if len(parts) != 2 or not all(x.isdigit() for x in parts):
            await callback.answer()
            return
        n, choice = int(parts[0]), int(parts[1])
        chat_id = callback.message.chat.id
        s = await self._load(chat_id)
        if not s or not s["cur"] or s["n"] != n:
            await callback.answer("This question is outdated.", show_alert=False)
            return
        await callback.answer()
        q = s["cur"]
        label = (q["options"][choice] if choice < len(q["options"])
                 else _t(s["language"], "skip" if choice == SKIP else "enough"))
        try:
            await callback.message.edit_text(f"{callback.message.text}\n\n👉 {label}")
        except TelegramBadRequest:
            pass
        await self._answer(chat_id, n, choice, "", callback.message)
