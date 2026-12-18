"""Start the Telegram bot and the background worker.

Run:  .venv/bin/python main.py
Needs: Redis running, Ollama running (for captions), .env with TELEGRAM_BOT_TOKEN.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app import assistant, captions
from app.bot import build_router
from app.config import load_config
from app.worker import run_worker


def _report_worker_exit(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    if exc := task.exception():
        logging.getLogger("app.worker").critical(
            "Worker STOPPED, jobs will not be processed until restart", exc_info=exc
        )


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()

    # Read timeout must be longer than the worker's 5 s BLPOP wait (redis-py defaults to 5 s).
    redis = Redis.from_url(cfg.redis_url, decode_responses=True, socket_timeout=30)
    try:
        await redis.ping()
    except RedisConnectionError:
        raise SystemExit("Redis isn't running. Start it with:  brew services start redis")

    warm_up = asyncio.create_task(captions.warm_up(cfg))  # load the local AI while the bot starts

    bot = Bot(cfg.telegram_token)
    dp = Dispatcher()
    dp.include_router(build_router(bot, redis, cfg))

    try:  # the menu next to the message box
        await bot.set_my_commands([
            BotCommand(command="new", description="Start a new post"),
            BotCommand(command="preferences", description="What I remember about your taste"),
            BotCommand(command="help", description="How it works"),
        ])
    except Exception as exc:
        logging.warning("Couldn't set the command menu: %s", exc)

    worker = asyncio.create_task(run_worker(bot, redis, cfg))
    worker.add_done_callback(_report_worker_exit)
    try:
        await dp.start_polling(bot)
    finally:
        worker.cancel()
        warm_up.cancel()
        await redis.aclose()
        await bot.session.close()
        await assistant.close()


if __name__ == "__main__":
    asyncio.run(main())
