r"""The Telegram gateway: reads updates from Telegram and puts them in RabbitMQ for main.py.

Run:  .venv\Scripts\python.exe gateway.py   (start.bat starts it in its own window)
Needs: Redis and RabbitMQ running, .env with TELEGRAM_BOT_TOKEN. Not used with TELEGRAM_VIA=polling.
It does no bot work itself, so it rarely needs a restart; main.py can restart without losing messages.
"""

import asyncio
import logging

from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app import updates
from app.config import load_config


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiormq").setLevel(logging.WARNING)
    cfg = load_config()
    if cfg.telegram_via != "rabbitmq":
        raise SystemExit("TELEGRAM_VIA=polling: main.py reads Telegram itself, the gateway isn't needed.")
    redis = Redis.from_url(cfg.redis_url, decode_responses=True, socket_timeout=30)
    try:
        await redis.ping()
    except RedisConnectionError:
        raise SystemExit("Redis isn't running. Start it with:  net start Redis")
    try:
        await updates.run_gateway(cfg, redis)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
