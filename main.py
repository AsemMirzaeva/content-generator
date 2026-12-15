"""Start the Telegram bot and the background worker.

Run:  .venv/bin/python main.py
Needs: Redis running, Ollama running (for captions), .env with TELEGRAM_BOT_TOKEN.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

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

    bot = Bot(cfg.telegram_token)
    dp = Dispatcher()
    dp.include_router(build_router(redis, cfg))

    worker = asyncio.create_task(run_worker(bot, redis, cfg))
    worker.add_done_callback(_report_worker_exit)
    try:
        await dp.start_polling(bot)
    finally:
        worker.cancel()
        await redis.aclose()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
