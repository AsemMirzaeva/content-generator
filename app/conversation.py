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


async def reset(redis: Redis, chat_id: int) -> None:
    """Start over: forget the conversation and the current choices (saved preferences stay)."""
    await redis.delete(HISTORY_KEY.format(chat_id=chat_id), OPTIONS_KEY.format(chat_id=chat_id),
                       BRIEF_KEY.format(chat_id=chat_id))
