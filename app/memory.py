"""Remembers each chat's last finished post in Redis, so follow-up messages can refer to it."""

import json
from typing import Any

from redis.asyncio import Redis

KEY = "contentgenerator:last:{chat_id}"
KEEP_SECONDS = 7 * 24 * 3600  # forget after a week


async def save_last(redis: Redis, chat_id: int, post: dict[str, Any]) -> None:
    await redis.set(KEY.format(chat_id=chat_id), json.dumps(post), ex=KEEP_SECONDS)


async def get_last(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None
