r"""Start the Telegram bot and the background workers.

Run:  .venv\Scripts\python.exe main.py   (and gateway.py, unless TELEGRAM_VIA=polling)
Needs: Redis running, RabbitMQ running (unless TELEGRAM_VIA=polling), Ollama running (for captions),
.env with TELEGRAM_BOT_TOKEN.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import MenuButtonCommands
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app import assistant, captions, jobs, menu, updates
from app.bot import build_router
from app.config import load_config
from app.worker import run_worker

PHOTO_WORKERS = 2  # photos and edits made at the same time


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
        raise SystemExit("Redis isn't running. Start it with:  net start Redis")

    if cfg.telegram_via == "rabbitmq":
        try:  # fail now, with a clear message, rather than on the first update
            await (await updates.connect(cfg)).close()
        except Exception as exc:
            raise SystemExit(f"RabbitMQ isn't reachable ({exc}). Start it with:  net start RabbitMQ\n"
                             "Or set TELEGRAM_VIA=polling in .env to read Telegram directly.")

    warm_up = asyncio.create_task(captions.warm_up(cfg))  # load the local AI while the bot starts

    bot = Bot(cfg.telegram_token)
    dp = Dispatcher()
    dp.include_router(build_router(bot, redis, cfg))

    try:  # the Menu button next to the message box, in the user's Telegram language
        for code in menu.COMMANDS:
            await bot.set_my_commands(menu.commands(code), language_code=code)
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception as exc:
        logging.warning("Couldn't set the command menu: %s", exc)

    # Two lines: one video worker (the graphics card makes one video at a time) and PHOTO_WORKERS for photos
    # and edits (online services), so a photo never waits behind a 4-minute video.
    if recovered := await jobs.recover(redis):  # jobs cut off when the bot last stopped
        logging.info("Put %s unfinished job(s) back in the line", recovered)
    workers = [asyncio.create_task(run_worker(bot, redis, cfg, video=True, name="videos"))]
    workers += [asyncio.create_task(run_worker(bot, redis, cfg, video=False, name=f"photos {n + 1}"))
                for n in range(PHOTO_WORKERS)]
    for worker in workers:
        worker.add_done_callback(_report_worker_exit)
    try:
        if cfg.telegram_via == "rabbitmq":
            # gateway.py reads Telegram and queues the updates in RabbitMQ; replies still go straight to Telegram.
            await updates.consume(dp, bot, redis, cfg)
        else:
            await dp.start_polling(bot)
    finally:
        for worker in workers:
            worker.cancel()
        warm_up.cancel()
        await redis.aclose()
        await bot.session.close()
        await assistant.close()


if __name__ == "__main__":
    asyncio.run(main())
