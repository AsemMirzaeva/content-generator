"""Telegram updates through RabbitMQ.

gateway.py (its own small process) long-polls Telegram and puts every update, as Telegram's raw JSON, in a
durable RabbitMQ queue. main.py reads the queue and hands each update to the aiogram dispatcher. Restarting
main.py loses nothing: updates wait in the queue until it's back.

Delivery is at least once:
- the gateway moves Telegram's offset past an update only after RabbitMQ confirmed it has stored it;
- the bot acknowledges an update only after its handler has finished (or failed), so an update cut off by
  a restart is handled again;
- a duplicate (the gateway died between storing and moving the offset) is skipped by its update_id, which
  is remembered in Redis while it's being handled and for a day after.
"""

import asyncio
import json
import logging
import os
import uuid
from typing import Any

import aio_pika
import aiohttp
from aio_pika.abc import AbstractIncomingMessage
from aiogram import Bot, Dispatcher
from aiogram.types import Update
from redis.asyncio import Redis

from app.config import Config

log = logging.getLogger(__name__)

QUEUE = "contentgenerator.telegram.updates"
HANDLED = "contentgenerator:update:{}"  # Redis key: this update_id has been handled
HANDLED_TTL = 86400
CLAIM_TTL = 3600  # a handler longer than this could run twice if its update is resent
RUN = f"run:{os.getpid()}:{uuid.uuid4().hex[:8]}"  # this bot run
GATEWAY_LOCK = "contentgenerator:gateway"  # only one gateway may poll Telegram (two would get 409 errors)
LOCK_TTL = 60
PREFETCH = 32  # updates the bot handles at the same time, like aiogram's own polling does with tasks
TELEGRAM_API = "https://api.telegram.org"
POLL_TIMEOUT = 30  # seconds Telegram holds a getUpdates request open when there's nothing new


async def connect(cfg: Config) -> aio_pika.abc.AbstractRobustConnection:
    """A connection that reconnects by itself if RabbitMQ restarts."""
    return await aio_pika.connect_robust(cfg.rabbitmq_url)


async def _declare(channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractQueue:
    return await channel.declare_queue(QUEUE, durable=True)


# ---------------------------------------------------------------- gateway: Telegram -> RabbitMQ

async def _keep_lock(redis: Redis, token: str) -> None:
    while True:
        await asyncio.sleep(LOCK_TTL / 3)
        if await redis.get(GATEWAY_LOCK) != token:
            raise SystemExit("Another gateway took over the Telegram connection; stopping this one.")
        await redis.expire(GATEWAY_LOCK, LOCK_TTL)


async def run_gateway(cfg: Config, redis: Redis) -> None:
    token = str(os.getpid())
    if not await redis.set(GATEWAY_LOCK, token, nx=True, ex=LOCK_TTL):
        raise SystemExit("A gateway is already running (only one may read from Telegram).")
    lock = asyncio.create_task(_keep_lock(redis, token))

    connection = await connect(cfg)
    channel = await connection.channel(publisher_confirms=True)
    await _declare(channel)
    # The token is part of the URL: never log the URL.
    url = f"{TELEGRAM_API}/bot{cfg.telegram_token}/getUpdates"
    offset: int | None = None
    pause = 1
    log.info("Gateway running: Telegram -> RabbitMQ queue %s", QUEUE)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT + 15)) as http:
            while True:
                if lock.done():
                    lock.result()  # raises the reason it stopped
                params: dict[str, Any] = {"timeout": POLL_TIMEOUT}
                if offset is not None:
                    params["offset"] = offset
                try:
                    async with http.post(url, json=params) as resp:
                        answer = await resp.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
                    log.warning("Couldn't reach Telegram (%s), retrying in %s s", type(exc).__name__, pause)
                    await asyncio.sleep(pause)
                    pause = min(pause * 2, 30)
                    continue
                if not answer.get("ok"):
                    # 409: something else (an old main.py with TELEGRAM_VIA=polling?) is also reading updates.
                    log.warning("Telegram refused getUpdates: %s %s", answer.get("error_code"),
                                answer.get("description"))
                    await asyncio.sleep(pause)
                    pause = min(pause * 2, 30)
                    continue
                pause = 1
                for update in answer["result"]:
                    await _publish(channel, update)
                    offset = update["update_id"] + 1  # confirmed with Telegram by the next getUpdates
    finally:
        lock.cancel()
        if await redis.get(GATEWAY_LOCK) == token:
            await redis.delete(GATEWAY_LOCK)
        await connection.close()


async def _publish(channel: aio_pika.abc.AbstractChannel, update: dict[str, Any]) -> None:
    """Store one update in RabbitMQ, retrying until it's confirmed (Telegram keeps it meanwhile)."""
    message = aio_pika.Message(json.dumps(update, ensure_ascii=False).encode(),
                               delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                               message_id=str(update["update_id"]), content_type="application/json")
    pause = 1
    while True:
        try:
            await channel.default_exchange.publish(message, routing_key=QUEUE)
            return
        except Exception as exc:  # RabbitMQ down or restarting: the robust connection reconnects
            log.warning("Couldn't store update %s in RabbitMQ (%s), retrying in %s s",
                        update["update_id"], exc, pause)
            await asyncio.sleep(pause)
            pause = min(pause * 2, 30)


# ---------------------------------------------------------------- bot: RabbitMQ -> dispatcher

async def consume(dp: Dispatcher, bot: Bot, redis: Redis, cfg: Config) -> None:
    """Hand the queued updates to the dispatcher until cancelled."""
    connection = await connect(cfg)
    running: set[asyncio.Task] = set()
    try:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=PREFETCH)
        queue = await _declare(channel)
        waiting = queue.declaration_result.message_count
        log.info("Reading Telegram updates from RabbitMQ (%s waiting)", waiting)
        async with queue.iterator() as messages:
            async for message in messages:
                task = asyncio.create_task(_handle(dp, bot, redis, message))
                running.add(task)
                task.add_done_callback(running.discard)
    finally:
        for task in running:  # unacknowledged: RabbitMQ gives them to the next run
            task.cancel()
        await connection.close()


async def _handle(dp: Dispatcher, bot: Bot, redis: Redis, message: AbstractIncomingMessage) -> None:
    try:
        data = json.loads(message.body)
        key = HANDLED.format(data["update_id"])
    except (ValueError, KeyError) as exc:
        log.error("Dropping a message that isn't a Telegram update: %s", exc)
        await message.reject()
        return
    # The key holds "done" once handled, or the run that is handling it now. A claim left by an earlier run
    # (stopped mid-update) is taken over; a copy that is done or already in hand in this run is skipped.
    if not await redis.set(key, RUN, nx=True, ex=CLAIM_TTL):
        if await redis.get(key) in ("done", RUN):
            await message.ack()  # a duplicate from the gateway
            return
        await redis.set(key, RUN, ex=CLAIM_TTL)
    try:
        await dp.feed_update(bot, Update.model_validate(data, context={"bot": bot}))
    except Exception:
        log.exception("Update %s failed", data["update_id"])  # not retried: it would likely fail again
    await redis.set(key, "done", ex=HANDLED_TTL)
    await message.ack()
