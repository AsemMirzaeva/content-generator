"""Redis job queue: the bot adds jobs, the worker takes them one at a time."""

import json
from typing import Any

from redis.asyncio import Redis

QUEUE_KEY = "contentgenerator:jobs"


async def enqueue(redis: Redis, job: dict[str, Any]) -> int:
    """Add a job and return its position in the queue."""
    return await redis.rpush(QUEUE_KEY, json.dumps(job))


async def dequeue(redis: Redis, timeout: int = 5) -> dict[str, Any] | None:
    item = await redis.blpop([QUEUE_KEY], timeout=timeout)
    return json.loads(item[1]) if item else None


async def requeue(redis: Redis, job: dict[str, Any]) -> None:
    await redis.rpush(QUEUE_KEY, json.dumps(job))
