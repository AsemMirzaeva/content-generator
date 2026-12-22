"""Each chat's conversation with the assistant, and the answer buttons it last offered (Redis)."""

import json
from typing import Any

from redis.asyncio import Redis

HISTORY_KEY = "contentgenerator:chat:{chat_id}"
OPTIONS_KEY = "contentgenerator:options:{chat_id}"
KEEP_SECONDS = 2 * 24 * 3600
MAX_MESSAGES = 30  # enough for a few posts; older messages are dropped


async def get_history(redis: Redis, chat_id: int) -> list[dict[str, str]]:
    raw = await redis.get(HISTORY_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else []


async def save_history(redis: Redis, chat_id: int, history: list[dict[str, str]]) -> None:
    await redis.set(HISTORY_KEY.format(chat_id=chat_id), json.dumps(history[-MAX_MESSAGES:]), ex=KEEP_SECONDS)


async def save_options(redis: Redis, chat_id: int, message_id: int | None, options: list[str]) -> None:
    await redis.set(OPTIONS_KEY.format(chat_id=chat_id),
                    json.dumps({"message_id": message_id, "options": options}), ex=KEEP_SECONDS)


async def get_options(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(OPTIONS_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None


# The choices for the post being discussed (shown to the user as a card), and the user's lasting
# preferences, saved from each created post and offered again for the next one.
BRIEF_KEY = "contentgenerator:brief:{chat_id}"
PREFS_KEY = "contentgenerator:prefs:{chat_id}"
PREFS_KEEP_SECONDS = 180 * 24 * 3600
LASTING = ("format", "style", "caption_tone", "caption_language", "avoid")  # not per-post things like the subject


async def get_brief(redis: Redis, chat_id: int) -> list[dict[str, str]]:
    raw = await redis.get(BRIEF_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else []


async def save_brief(redis: Redis, chat_id: int, brief: list[dict[str, str]]) -> None:
    await redis.set(BRIEF_KEY.format(chat_id=chat_id), json.dumps(brief), ex=KEEP_SECONDS)


async def get_prefs(redis: Redis, chat_id: int) -> list[dict[str, str]]:
    raw = await redis.get(PREFS_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else []


async def remember_prefs(redis: Redis, chat_id: int, brief: list[dict[str, str]]) -> None:
    """Keep the lasting choices of a created post; older ones stay unless replaced."""
    prefs = {p["key"]: p for p in await get_prefs(redis, chat_id)}
    prefs.update({b["key"]: b for b in brief if b["key"] in LASTING})
    ordered = [prefs[k] for k in LASTING if k in prefs]
    await redis.set(PREFS_KEY.format(chat_id=chat_id), json.dumps(ordered), ex=PREFS_KEEP_SECONDS)


async def forget_prefs(redis: Redis, chat_id: int) -> None:
    await redis.delete(PREFS_KEY.format(chat_id=chat_id))


# The language the user chose at /start (a name like "Russian", or whatever they typed), and whether the
# bot is waiting for them to type one.
LANG_KEY = "contentgenerator:lang:{chat_id}"
LANG_WAIT_KEY = "contentgenerator:lang_wait:{chat_id}"


async def get_language(redis: Redis, chat_id: int) -> str | None:
    return await redis.get(LANG_KEY.format(chat_id=chat_id))


async def set_language(redis: Redis, chat_id: int, language: str) -> None:
    await redis.set(LANG_KEY.format(chat_id=chat_id), language, ex=PREFS_KEEP_SECONDS)
    await redis.delete(LANG_WAIT_KEY.format(chat_id=chat_id))


async def wait_for_language(redis: Redis, chat_id: int) -> None:
    await redis.set(LANG_WAIT_KEY.format(chat_id=chat_id), "1", ex=KEEP_SECONDS)


async def stop_waiting_for_language(redis: Redis, chat_id: int) -> None:
    await redis.delete(LANG_WAIT_KEY.format(chat_id=chat_id))


async def is_waiting_for_language(redis: Redis, chat_id: int) -> bool:
    return bool(await redis.exists(LANG_WAIT_KEY.format(chat_id=chat_id)))


# A photo the user sent, waiting for them to choose the platform and what to do with it.
UPLOAD_KEY = "contentgenerator:upload:{chat_id}"


async def save_upload(redis: Redis, chat_id: int, upload: dict[str, Any]) -> None:
    await redis.set(UPLOAD_KEY.format(chat_id=chat_id), json.dumps(upload), ex=KEEP_SECONDS)


async def get_upload(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(UPLOAD_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None


async def clear_upload(redis: Redis, chat_id: int) -> None:
    await redis.delete(UPLOAD_KEY.format(chat_id=chat_id))


# The size the user chose for the coming video post (a resolution of presets.VIDEO_SIZES).
SIZE_KEY = "contentgenerator:size:{chat_id}"


async def get_size(redis: Redis, chat_id: int) -> str | None:
    return await redis.get(SIZE_KEY.format(chat_id=chat_id))


async def set_size(redis: Redis, chat_id: int, resolution: str | None) -> None:
    if resolution:
        await redis.set(SIZE_KEY.format(chat_id=chat_id), resolution, ex=KEEP_SECONDS)
    else:
        await redis.delete(SIZE_KEY.format(chat_id=chat_id))


# The video questions after the first frame is confirmed: {"stem", "message_id", "seconds"}.
VIDEO_KEY = "contentgenerator:video:{chat_id}"


async def get_video_choice(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(VIDEO_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None


async def save_video_choice(redis: Redis, chat_id: int, choice: dict[str, Any]) -> None:
    await redis.set(VIDEO_KEY.format(chat_id=chat_id), json.dumps(choice), ex=KEEP_SECONDS)


async def clear_video_choice(redis: Redis, chat_id: int) -> None:
    await redis.delete(VIDEO_KEY.format(chat_id=chat_id))


# Where the user is in the New post button questions: {"step": 0.., "video": bool, "message_id": int}.
WIZARD_KEY = "contentgenerator:wizard:{chat_id}"


async def get_wizard(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(WIZARD_KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None


async def save_wizard(redis: Redis, chat_id: int, state: dict[str, Any]) -> None:
    await redis.set(WIZARD_KEY.format(chat_id=chat_id), json.dumps(state), ex=KEEP_SECONDS)


async def clear_wizard(redis: Redis, chat_id: int) -> None:
    await redis.delete(WIZARD_KEY.format(chat_id=chat_id))


async def reset(redis: Redis, chat_id: int) -> None:
    """Start over: forget the conversation and the current choices (saved preferences stay)."""
    await redis.delete(HISTORY_KEY.format(chat_id=chat_id), OPTIONS_KEY.format(chat_id=chat_id),
                       BRIEF_KEY.format(chat_id=chat_id), WIZARD_KEY.format(chat_id=chat_id))
