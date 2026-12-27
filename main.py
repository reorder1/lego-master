"""Entrypoint for lego-master Discord bot and lightweight web admin dashboard."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

from aiohttp import web

from bot.client import LegoMasterBot
from bot.redeemer import RedeemerManager
from bot.services import LegoMasterService
from config import load_settings
from db import Database
from web.server import create_web_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("lego-master")


async def run() -> None:
    settings = load_settings()
    db = Database(settings)
    await db.connect()
    service = LegoMasterService(db)
    redeemer = RedeemerManager(db)

    bot: LegoMasterBot | None = None
    if settings.discord_token:
        bot = LegoMasterBot(settings=settings, db=db, service=service, redeemer=redeemer)
    else:
        logger.warning(
            "DISCORD_TOKEN is not set. Running web admin dashboard only until DISCORD_TOKEN is configured."
        )

    runner: web.AppRunner | None = None
    if settings.enable_web_admin:
        app = create_web_app(settings=settings, db=db, service=service, bot=bot, redeemer=redeemer)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=settings.port)
        await site.start()
        logger.info("Web admin dashboard listening on http://0.0.0.0:%d", settings.port)
        if not settings.admin_password:
            logger.warning(
                "ADMIN_PASSWORD is empty — dashboard routes will return 503 until ADMIN_PASSWORD is set."
            )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        if bot is not None:
            bot_task = asyncio.create_task(bot.start(settings.discord_token))
            stop_task = asyncio.create_task(stop_event.wait())
            done, pending = await asyncio.wait(
                {bot_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if bot_task in done:
                exc = bot_task.exception()
                if exc is not None:
                    raise exc
        else:
            await stop_event.wait()
    finally:
        if bot is not None and not bot.is_closed():
            await bot.close()
        if runner is not None:
            await runner.cleanup()
        await db.close()
        logger.info("lego-master stopped cleanly.")


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
