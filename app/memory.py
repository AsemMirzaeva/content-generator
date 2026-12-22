"""Remembers each chat's posts in Redis: the last one (for follow-up edits) and a short history
(for the History button and so the assistant can refer to earlier posts)."""

import json
import time
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

KEY = "contentgenerator:last:{chat_id}"
KEEP_SECONDS = 7 * 24 * 3600  # forget after a week
POSTS_KEY = "contentgenerator:posts:{chat_id}"
POSTS_KEEP_SECONDS = 90 * 24 * 3600
MAX_POSTS = 10


def post_id(post: dict[str, Any]) -> str:
    """A post keeps its id through edits and videos (older posts get one from their photo's file name)."""
    return post.get("id") or Path(post.get("image_path", "")).stem


async def save_last(redis: Redis, chat_id: int, post: dict[str, Any]) -> None:
    """Save the post as the chat's last one, and put it (newest first) in the chat's history."""
    post = {**post, "id": post_id(post), "created": post.get("created") or time.time()}
    await redis.set(KEY.format(chat_id=chat_id), json.dumps(post), ex=KEEP_SECONDS)
    posts = [p for p in await get_posts(redis, chat_id) if p["id"] != post["id"]]
    posts.insert(0, post)
    await redis.set(POSTS_KEY.format(chat_id=chat_id), json.dumps(posts[:MAX_POSTS]), ex=POSTS_KEEP_SECONDS)


async def clear_last(redis: Redis, chat_id: int) -> None:
    """Start from scratch: no post is "the current one" any more (it stays in the history)."""
    await redis.delete(KEY.format(chat_id=chat_id))


async def get_last(redis: Redis, chat_id: int) -> dict[str, Any] | None:
    raw = await redis.get(KEY.format(chat_id=chat_id))
    return json.loads(raw) if raw else None


async def get_posts(redis: Redis, chat_id: int) -> list[dict[str, Any]]:
    """The chat's recent posts, newest first."""
    raw = await redis.get(POSTS_KEY.format(chat_id=chat_id))
    if raw:
        return json.loads(raw)
    last = await get_last(redis, chat_id)  # a post made before the history existed
    return [{**last, "id": post_id(last)}] if last and post_id(last) else []
