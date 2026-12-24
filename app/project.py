"""Storyboard videos (3-30 s): the user describes the video once, picks the length, approves one keyframe per
shot, and then the clips are made one by one on the graphics card, each from its own keyframe.

A project lives in a Redis hash for 7 days; its files are in outputs/projects/<id>/
(keyframe04_v1.png, clip04_v1.mp4, merged_<n>.mp4). Old versions are kept, so a redo can be undone.

States:
    draft -> storyboard_ready -> generating -> review -> done
    generating <-> paused;  paused -> editing -> paused;  review -> editing -> review;  paused -> cancelled
"editing" remembers the state it came from in "prev".

Every button carries the project id and its version number ("ver"); the version changes with every state change,
so a press on an outdated button is ignored. Every queued clip job carries the project's "run"; Stop, Continue
and Cancel change it, so a job queued before them is dropped and never starts a second chain.
"""

import json
import logging
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from app.config import Config

log = logging.getLogger(__name__)

KEY = "contentgenerator:project:{pid}"
ACTIVE_KEY = "contentgenerator:project:active:{chat_id}"  # the project waiting for this chat's typed answer
KEEP_SECONDS = 7 * 24 * 3600
MAX_SECONDS = 30
MIN_SECONDS = 3
LENGTH_BUTTONS = (3, 5, 10, 30)
JSON_FIELDS = ("shots", "lengths", "questions", "answers")


# Styles asked with buttons after the description: key -> (what the image AI is told, button per language).
STYLES = {
    "photo": ("the same look as the user's photo", {"English": "🖼 Like my photo", "Russian": "🖼 Как моё фото",
                                                  "Uzbek": "🖼 Rasmimdagidek"}),
    "real": ("photorealistic, real camera footage, natural light",
             {"English": "📸 Realistic", "Russian": "📸 Реалистично", "Uzbek": "📸 Real"}),
    "cinema": ("cinematic film look, dramatic lighting, shallow depth of field",
               {"English": "🎬 Cinematic", "Russian": "🎬 Кинематографично", "Uzbek": "🎬 Kinematografik"}),
    "cartoon": ("2D cartoon illustration, bold clean outlines, bright flat colors",
                {"English": "🎨 Cartoon", "Russian": "🎨 Мультфильм", "Uzbek": "🎨 Multfilm"}),
    "3d": ("3D animated film style, soft lighting, cute stylized characters",
           {"English": "🧸 3D animation", "Russian": "🧸 3D-анимация", "Uzbek": "🧸 3D animatsiya"}),
    "anime": ("anime style, cel shading, vivid colors",
              {"English": "🌸 Anime", "Russian": "🌸 Аниме", "Uzbek": "🌸 Anime"}),
}


def style_label(key: str, language: str | None) -> str:
    labels = STYLES[key][1]
    return labels.get(language or "", labels["English"])


def split_duration(total: int) -> list[int]:
    """As many 3 s clips as fit; the leftover seconds go to the last clips (one extra second each).
    3 -> [3], 5 -> [5], 8 -> [4, 4], 10 -> [3, 3, 4], 30 -> 10 x [3]. Every clip is 3-5 s."""
    if not MIN_SECONDS <= total <= MAX_SECONDS:
        raise ValueError("Length must be 3-30 seconds")
    n, extra = divmod(total, 3)
    return [3] * (n - extra) + [4] * extra if n > 1 else [total]


def minutes_for(lengths: list[int]) -> int:
    """About how long the graphics card needs for these clips (measured: 3 s about 2.3 min, 5 s about 4 min)."""
    per_clip = {3: 2.3, 4: 3.0, 5: 4.0}
    return max(1, round(sum(per_clip.get(s, 3.0) for s in lengths)))


# ---- storage -----------------------------------------------------------------------------------------------

def folder(cfg: Config, pid: str) -> Path:
    path = cfg.output_dir / "projects" / pid
    path.mkdir(parents=True, exist_ok=True)
    return path


async def create(redis: Redis, chat_id: int, preset: str, resolution: str, language: str | None,
                 first_frame: str = "", photo: str = "") -> str:
    """first_frame: a photo (the user's own, or one the bot made) that becomes shot 1's frame; photo: what's in it."""
    pid = secrets.token_hex(4)
    await save(redis, pid, chat_id=chat_id, preset=preset, resolution=resolution, language=language or "",
               status="draft", prev="", ver=1, run=0, awaiting="describe", idea="", seconds=0,
               lengths=[], shots=[], message_id=0, control_id=0, caption="", first_frame=first_frame, photo=photo,
               style="", want_seconds=0)
    await redis.set(ACTIVE_KEY.format(chat_id=chat_id), pid, ex=KEEP_SECONDS)
    return pid


async def get(redis: Redis, pid: str) -> dict[str, Any] | None:
    raw = await redis.hgetall(KEY.format(pid=pid))
    if not raw:
        return None
    p: dict[str, Any] = {"id": pid}
    for key, value in raw.items():
        if key in JSON_FIELDS or key.startswith("clip:"):
            p[key] = json.loads(value)
        elif key in ("chat_id", "ver", "run", "seconds", "message_id", "control_id", "want_seconds"):
            p[key] = int(value) if value else 0
        else:
            p[key] = value
    return p


async def save(redis: Redis, pid: str, **fields: Any) -> None:
    """Write only the given fields (each is its own hash field, so the bot and the worker don't overwrite
    each other's changes)."""
    data = {k: json.dumps(v) if (k in JSON_FIELDS or k.startswith("clip:")) else
            ("" if v is None else str(v)) for k, v in fields.items()}
    key = KEY.format(pid=pid)
    await redis.hset(key, mapping=data)
    await redis.expire(key, KEEP_SECONDS)


async def drop_clips(redis: Redis, pid: str, indexes: list[int]) -> None:
    """Forget clips (their files stay on disk): they started from an ending that has changed."""
    if indexes:
        await redis.hdel(KEY.format(pid=pid), *(f"clip:{i}" for i in indexes))


async def bump(redis: Redis, pid: str, run: bool = False, **fields: Any) -> dict[str, Any]:
    """A state change: new version number (old buttons stop working), optionally a new run (queued clip jobs
    are dropped). Returns the updated project."""
    key = KEY.format(pid=pid)
    await redis.hincrby(key, "ver", 1)
    if run:
        await redis.hincrby(key, "run", 1)
    if fields:
        await save(redis, pid, **fields)
    return await get(redis, pid)


async def active(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    pid = await redis.get(ACTIVE_KEY.format(chat_id=chat_id))
    return await get(redis, pid) if pid else None


async def clear_active(redis: Redis, chat_id: int) -> None:
    """A fresh start: typed messages stop going to the project (it keeps running; its buttons still work)."""
    await redis.delete(ACTIVE_KEY.format(chat_id=chat_id))


def clip(p: dict[str, Any], i: int) -> dict[str, Any] | None:
    """{"versions": [paths], "current": index, "motion": str} of a finished clip, or None."""
    return p.get(f"clip:{i}")


def clip_path(p: dict[str, Any], i: int) -> Path | None:
    c = clip(p, i)
    return Path(c["versions"][c["current"]]) if c and c.get("versions") else None


def finished(p: dict[str, Any]) -> list[int]:
    return [i for i in range(len(p["lengths"])) if clip_path(p, i) and clip_path(p, i).exists()]


def first_unfinished(p: dict[str, Any]) -> int | None:
    done = set(finished(p))
    return next((i for i in range(len(p["lengths"])) if i not in done), None)


def keyframe(p: dict[str, Any], i: int) -> Path:
    shot = p["shots"][i]
    return Path(shot["keyframes"][shot["current"]])


def finished_seconds(p: dict[str, Any]) -> int:
    return sum(p["lengths"][i] for i in finished(p))


# ---- files -------------------------------------------------------------------------------------------------

def next_name(cfg: Config, pid: str, kind: str, i: int, suffix: str) -> Path:
    """keyframe04_v1.png, clip04_v2.mp4…: the first free version number."""
    base = folder(cfg, pid)
    v = 1
    while (base / f"{kind}{i + 1:02d}_v{v}{suffix}").exists():
        v += 1
    return base / f"{kind}{i + 1:02d}_v{v}{suffix}"


def merge(cfg: Config, p: dict[str, Any]) -> Path:
    """All finished clips, in order, as one MP4 (the clips are encoded alike, so they're joined without
    re-encoding; if that fails, they're re-encoded)."""
    parts = [clip_path(p, i) for i in finished(p)]
    dest = folder(cfg, p["id"]) / f"merged_{len(parts):02d}.mp4"
    if len(parts) == 1:
        dest.write_bytes(parts[0].read_bytes())
        return dest
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "clips.txt"
        listing.write_text("".join(f"file '{part.as_posix()}'\n" for part in parts), encoding="utf-8")
        base = ["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing)]
        try:
            subprocess.run([*base, "-c", "copy", "-movflags", "+faststart", str(dest)], check=True)
        except subprocess.CalledProcessError:
            log.warning("Joining clips without re-encoding failed, re-encoding")
            subprocess.run([*base, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-movflags",
                            "+faststart", "-an", str(dest)], check=True)
    return dest


# ---- texts -------------------------------------------------------------------------------------------------

TEXTS = {
    "English": {
        "describe": "🎬 Describe your video in one message: what happens, where, the style and the mood.\n"
                    "For example: «a barista makes latte art in a cozy café at sunrise, cinematic»",
        "describe_photo": "🎬 Your photo is the first frame. Describe in one message what happens in the video.\n"
                          "For example: «she smiles, turns around and walks toward the sea»",
        "length": "⏱ How long should the video be? Tap a length or type any number from 3 to 30 seconds.\n\n"
                  "⚠️ Longer takes longer: the graphics card needs about 2–3 min per 3 seconds "
                  "(30 seconds ≈ 25 min).",
        "style": "🎨 Which style?\nTap one, or type your own (for example «watercolor»).",
        "len_btn": "{n} s",
        "bad_length": "⚠️ The length must be from 3 to 30 seconds. Type a number from 3 to 30, or tap a button.",
        "plan": "👍 {seconds} seconds. 🎬 Starting the video now.",
        "q_intro": "💬 While I'm making it, a few questions to make the next parts better. "
                   "Tap an answer, type your own, or skip.",
        "q": "❓ {n}/{total}. {question}",
        "q_skip": "⏭ Skip",
        "q_enough": "✅ Enough questions",
        "q_thanks": "👍 Thanks! I'll use your answers in the next parts.",
        "chunks": "ℹ️ The video is made in parts of 3-5 seconds, each continuing from the end of the one before. "
                  "Small jumps can show where parts meet.",
        "later_redo": "The parts after it will be made again, so the video stays one smooth shot.",
        "planning": "✍️ Planning the shots…",
        "drawing": "🎨 Drawing the frames: {done} of {count}…",
        "no_plan": "⚠️ I couldn't plan the shots right now (no AI answered). Send your description again in a minute.",
        "board": "🎞 The key frames of your {seconds}-second video are above.\n\n"
                 "Approve all, or change one frame. No video is made before you approve.\n"
                 "Making the video then takes about {minutes} min.",
        "approve": "✅ Approve all",
        "edit_frame": "✏️ Edit a frame",
        "redo_frame": "🔄 Redraw a frame",
        "cancel": "🗑 Cancel project",
        "which_frame": "Which frame?",
        "back": "↩️ Back",
        "write_frame": "✏️ Write what to change in frame {n}.\nFor example: «make her coat red»",
        "frame_working": "🎨 Frame {n}: working on it…",
        "frame_done": "🎞 Frame {n} (new)",
        "frame_changed": "✏️ I changed: {summary}",
        "frame_failed": "Frame {n} couldn't be redrawn right now; the old one stays. Try again in a minute.",
        "clip_failed": "Something went wrong with this clip. Tap Continue to try again.",
        "approved": "🎬 Making the video part by part from your photo, about {minutes} min in total. "
                    "You'll see it grow here after each part.",
        "making": "🎬 Making the video…",
        "progress": "🎬 {done} of {total} seconds ready, making the rest now.\n"
                    "Tap ❌ to stop: what's finished is kept.",
        "stop": "❌ Stop",
        "paused": "⏸ Paused at {done} of {total} s. Finished clips are kept.\nWhat next?",
        "edit_clip": "✏️ Edit a clip",
        "continue": "▶️ Continue",
        "which_clip": "Which clip?",
        "write_clip": "✏️ Write what to change in clip {n}.\nFor example: «she turns and smiles» or «make the sky darker»",
        "clip_working": "✏️ Remaking clip {n}…",
        "review": "🎬 All {count} clips are ready: {total} s.\nRedo or edit a clip, or tap ✅ Finish.",
        "redo_clip": "🔄 Redo a clip",
        "finish": "✅ Finish",
        "versions": "Clip {n} has {count} versions. Pick one, or make a new one.",
        "version": "v{v}",
        "new_version": "🔄 New version",
        "cancelled": "🗑 Project cancelled. The finished clips are kept on the computer.",
        "done": "✅ Your video is finished: {total} s.",
        "use_buttons": "👆 Use the buttons under the video project above, or tap 🆕 New post to start something new.",
        "outdated": "This button is outdated.",
        "no_ai_change": "⚠️ No AI answered, so I used your words as they are.",
    },
    "Russian": {
        "describe": "🎬 Опишите видео одним сообщением: что происходит, где, стиль и настроение.\n"
                    "Например: «бариста рисует латте-арт в уютном кафе на рассвете, кинематографично»",
        "describe_photo": "🎬 Ваше фото — первый кадр. Опишите одним сообщением, что происходит в видео.\n"
                          "Например: «она улыбается, поворачивается и идёт к морю»",
        "length": "⏱ Какой длины видео? Нажмите кнопку или напишите любое число от 3 до 30 секунд.\n\n"
                  "⚠️ Чем длиннее, тем дольше: видеокарте нужно примерно 2–3 мин на каждые 3 секунды "
                  "(30 секунд ≈ 25 мин).",
        "style": "🎨 Какой стиль?\nНажмите или напишите свой (например, «акварель»).",
        "len_btn": "{n} с",
        "bad_length": "⚠️ Длина — от 3 до 30 секунд. Напишите число от 3 до 30 или нажмите кнопку.",
        "plan": "👍 Видео на {seconds} с. 🎬 Начинаю делать видео.",
        "q_intro": "💬 Пока я делаю видео, несколько вопросов, чтобы следующие части были лучше. "
                   "Нажмите ответ, напишите свой или пропустите.",
        "q": "❓ {n}/{total}. {question}",
        "q_skip": "⏭ Пропустить",
        "q_enough": "✅ Хватит вопросов",
        "q_thanks": "👍 Спасибо! Я учту ваши ответы в следующих частях.",
        "chunks": "ℹ️ Видео создаётся частями по 3-5 секунд, каждая продолжает конец предыдущей. "
                  "На стыках частей возможны небольшие скачки.",
        "later_redo": "Части после неё будут сделаны заново, чтобы видео оставалось одним плавным кадром.",
        "planning": "✍️ Планирую сцены…",
        "drawing": "🎨 Рисую кадры: {done} из {count}…",
        "no_plan": "⚠️ Сейчас не получилось спланировать сцены (ИИ не ответил). Пришлите описание ещё раз через минуту.",
        "board": "🎞 Выше — ключевые кадры вашего видео на {seconds} с.\n\n"
                 "Одобрите все или измените один кадр. Видео не делается до одобрения.\n"
                 "Потом видео создаётся примерно {minutes} мин.",
        "approve": "✅ Одобрить все",
        "edit_frame": "✏️ Изменить кадр",
        "redo_frame": "🔄 Перерисовать кадр",
        "cancel": "🗑 Отменить проект",
        "which_frame": "Какой кадр?",
        "back": "↩️ Назад",
        "write_frame": "✏️ Напишите, что изменить в кадре {n}.\nНапример: «сделай её пальто красным»",
        "frame_working": "🎨 Кадр {n}: работаю…",
        "frame_done": "🎞 Кадр {n} (новый)",
        "frame_changed": "✏️ Что я изменил: {summary}",
        "frame_failed": "Кадр {n} сейчас не получилось перерисовать, остался старый. Попробуйте через минуту.",
        "clip_failed": "С этой сценой что-то пошло не так. Нажмите «Продолжить», чтобы попробовать снова.",
        "approved": "🎬 Делаю видео по частям из вашего фото, всего примерно {minutes} мин. "
                    "Видео будет расти здесь после каждой части.",
        "making": "🎬 Делаю видео…",
        "progress": "🎬 Готово {done} из {total} с, делаю остальное.\n"
                    "Нажмите ❌, чтобы остановить: готовое сохранится.",
        "stop": "❌ Стоп",
        "paused": "⏸ Пауза на {done} из {total} с. Готовые сцены сохранены.\nЧто дальше?",
        "edit_clip": "✏️ Изменить сцену",
        "continue": "▶️ Продолжить",
        "which_clip": "Какую сцену?",
        "write_clip": "✏️ Напишите, что изменить в сцене {n}.\nНапример: «она поворачивается и улыбается» или «сделай небо темнее»",
        "clip_working": "✏️ Переделываю сцену {n}…",
        "review": "🎬 Все {count} сцен готовы: {total} с.\nПеределайте или измените сцену, или нажмите ✅ Готово.",
        "redo_clip": "🔄 Переделать сцену",
        "finish": "✅ Готово",
        "versions": "У сцены {n} есть {count} версии. Выберите одну или сделайте новую.",
        "version": "v{v}",
        "new_version": "🔄 Новая версия",
        "cancelled": "🗑 Проект отменён. Готовые сцены сохранены на компьютере.",
        "done": "✅ Видео готово: {total} с.",
        "use_buttons": "👆 Используйте кнопки под видеопроектом выше или нажмите 🆕 Новый пост, чтобы начать новое.",
        "outdated": "Эта кнопка устарела.",
        "no_ai_change": "⚠️ ИИ не ответил, поэтому я использовал ваши слова как есть.",
    },
    "Uzbek": {
        "describe": "🎬 Videoni bitta xabarda tasvirlab bering: nima bo'ladi, qayerda, uslub va kayfiyat.\n"
                    "Masalan: «barista tongda shinam kafeda latte-art chizadi, kinematografik»",
        "describe_photo": "🎬 Rasmingiz birinchi kadr bo'ladi. Videoda nima bo'lishini bitta xabarda yozing.\n"
                          "Masalan: «u jilmayadi, o'giriladi va dengiz tomon yuradi»",
        "length": "⏱ Video qancha davom etsin? Tugmani bosing yoki 3 dan 30 gacha istalgan sonni yozing.\n\n"
                  "⚠️ Qancha uzun bo'lsa, shuncha uzoq: videokartaga har 3 soniya uchun taxminan 2–3 daqiqa "
                  "kerak (30 soniya ≈ 25 daqiqa).",
        "style": "🎨 Qaysi uslub?\nTanlang yoki o'zingiz yozing (masalan, «akvarel»).",
        "len_btn": "{n} s",
        "bad_length": "⚠️ Uzunlik 3 dan 30 soniyagacha bo'lishi kerak. 3 dan 30 gacha son yozing yoki tugmani bosing.",
        "plan": "👍 {seconds} soniya. 🎬 Videoni boshlayapman.",
        "q_intro": "💬 Video tayyorlanayotganda keyingi qismlar yaxshiroq bo'lishi uchun bir nechta savol. "
                   "Javobni bosing, o'zingiznikini yozing yoki o'tkazib yuboring.",
        "q": "❓ {n}/{total}. {question}",
        "q_skip": "⏭ O'tkazib yuborish",
        "q_enough": "✅ Savollar yetarli",
        "q_thanks": "👍 Rahmat! Javoblaringizni keyingi qismlarda hisobga olaman.",
        "chunks": "ℹ️ Video 3-5 soniyalik qismlarda yaratiladi, har biri oldingisining oxiridan davom etadi. "
                  "Qismlar ulangan joyda kichik sakrashlar bo'lishi mumkin.",
        "later_redo": "Undan keyingi qismlar qaytadan yaratiladi, shunda video bitta silliq kadr bo'lib qoladi.",
        "planning": "✍️ Sahnalarni rejalashtiryapman…",
        "drawing": "🎨 Kadrlarni chizyapman: {count} tadan {done} tasi…",
        "no_plan": "⚠️ Hozir sahnalarni rejalashtira olmadim (AI javob bermadi). Bir daqiqadan keyin tavsifni qayta yuboring.",
        "board": "🎞 {seconds} soniyalik videongizning asosiy kadrlari yuqorida.\n\n"
                 "Hammasini tasdiqlang yoki bitta kadrni o'zgartiring. Tasdiqlashdan oldin video yaratilmaydi.\n"
                 "Keyin video taxminan {minutes} daqiqada tayyorlanadi.",
        "approve": "✅ Hammasini tasdiqlash",
        "edit_frame": "✏️ Kadrni o'zgartirish",
        "redo_frame": "🔄 Kadrni qayta chizish",
        "cancel": "🗑 Loyihani bekor qilish",
        "which_frame": "Qaysi kadr?",
        "back": "↩️ Orqaga",
        "write_frame": "✏️ {n}-kadrda nimani o'zgartirish kerakligini yozing.\nMasalan: «paltosini qizil qil»",
        "frame_working": "🎨 {n}-kadr: ishlayapman…",
        "frame_done": "🎞 {n}-kadr (yangi)",
        "frame_changed": "✏️ Nimani o'zgartirdim: {summary}",
        "frame_failed": "{n}-kadrni hozir qayta chizib bo'lmadi, eskisi qoldi. Bir daqiqadan keyin urinib ko'ring.",
        "clip_failed": "Bu sahnada xatolik yuz berdi. Qayta urinish uchun «Davom etish» ni bosing.",
        "approved": "🎬 Videoni rasmingizdan qism-qism yaratyapman, jami taxminan {minutes} daqiqa. "
                    "Har bir qismdan keyin video shu yerda uzayib boradi.",
        "making": "🎬 Videoni yaratyapman…",
        "progress": "🎬 {total} s dan {done} s tayyor, qolganini yaratyapman.\n"
                    "To'xtatish uchun ❌ ni bosing: tayyor qismi saqlanadi.",
        "stop": "❌ To'xtatish",
        "paused": "⏸ {total} s dan {done} s da to'xtatildi. Tayyor sahnalar saqlandi.\nKeyin nima qilamiz?",
        "edit_clip": "✏️ Sahnani o'zgartirish",
        "continue": "▶️ Davom etish",
        "which_clip": "Qaysi sahna?",
        "write_clip": "✏️ {n}-sahnada nimani o'zgartirish kerakligini yozing.\nMasalan: «u o'girilib jilmayadi» yoki «osmonni qoraroq qil»",
        "clip_working": "✏️ {n}-sahnani qayta yaratyapman…",
        "review": "🎬 Barcha {count} ta sahna tayyor: {total} s.\nSahnani qayta yarating yoki o'zgartiring, yoki ✅ Tayyor ni bosing.",
        "redo_clip": "🔄 Sahnani qayta yaratish",
        "finish": "✅ Tayyor",
        "versions": "{n}-sahnaning {count} ta versiyasi bor. Birini tanlang yoki yangisini yarating.",
        "version": "v{v}",
        "new_version": "🔄 Yangi versiya",
        "cancelled": "🗑 Loyiha bekor qilindi. Tayyor sahnalar kompyuterda saqlandi.",
        "done": "✅ Videongiz tayyor: {total} s.",
        "use_buttons": "👆 Yuqoridagi video loyiha ostidagi tugmalardan foydalaning yoki yangisini boshlash uchun 🆕 Yangi post ni bosing.",
        "outdated": "Bu tugma eskirgan.",
        "no_ai_change": "⚠️ AI javob bermadi, shuning uchun so'zlaringizni o'zgarishsiz ishlatdim.",
    },
}


def t(p_or_language: dict[str, Any] | str | None, key: str, /, **values: Any) -> str:
    language = p_or_language.get("language") if isinstance(p_or_language, dict) else p_or_language
    return TEXTS.get(language or "", TEXTS["English"])[key].format(**values)


def parts_text(lengths: list[int]) -> str:
    """[3, 3, 4] -> '3 + 3 + 4 s'; ten 3 s clips -> '10 × 3 s'."""
    if len(lengths) <= 3:
        return " + ".join(str(s) for s in lengths) + " s"
    groups = [(lengths.count(s), s) for s in sorted(set(lengths))]
    return " + ".join(f"{n} × {s}" for n, s in groups) + " s"
