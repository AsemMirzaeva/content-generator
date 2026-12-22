"""Redis job queues, two lines so photos never wait behind videos:
- videos: made on this PC's graphics card, one at a time;
- photos and edits: made by online services, several at a time.

A job being worked on is kept in its line's "working" list until it's done, so if the bot stops in the middle
(a restart, a crash, the PC turned off), `recover` puts it back at the front of its line at the next start.
"""

import json
from typing import Any

from redis.asyncio import Redis

QUEUE_KEY = "contentgenerator:jobs"  # photos and edits (the old single queue's name, so waiting jobs are kept)
VIDEO_QUEUE_KEY = "contentgenerator:jobs:video"
WORKING = ":working"  # suffix of the list of jobs being worked on


def _key(job: dict[str, Any]) -> str:
    return VIDEO_QUEUE_KEY if job.get("video") else QUEUE_KEY


async def enqueue(redis: Redis, job: dict[str, Any]) -> int:
    """Add a job to its line and return its position there (1 = next)."""
    return await redis.rpush(_key(job), json.dumps(job))


async def dequeue(redis: Redis, video: bool, timeout: int = 5) -> tuple[dict[str, Any], str] | None:
    """The next job of a line and its raw text (pass that to `done`). The job is kept as "working" until then."""
    key = VIDEO_QUEUE_KEY if video else QUEUE_KEY
    raw = await redis.blmove(key, key + WORKING, timeout, "LEFT", "RIGHT")
    return (json.loads(raw), raw) if raw else None


async def done(redis: Redis, raw: str, video: bool) -> None:
    """The job is finished (or given up): forget it."""
    key = VIDEO_QUEUE_KEY if video else QUEUE_KEY
    await redis.lrem(key + WORKING, 1, raw)


async def requeue(redis: Redis, job: dict[str, Any]) -> None:
    await redis.rpush(_key(job), json.dumps(job))


async def recover(redis: Redis) -> int:
    """At start: jobs that were being worked on when the bot stopped go back to the front of their line."""
    moved = 0
    for key in (QUEUE_KEY, VIDEO_QUEUE_KEY):
        while await redis.lmove(key + WORKING, key, "RIGHT", "LEFT"):
            moved += 1
    return moved
