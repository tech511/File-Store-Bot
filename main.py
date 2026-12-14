"""main.py - starts the main bot and restores all saved clones."""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import config
from database import ban_info, bot_info
from handler import ban, panal, records, start, unban
from service import clone, clonemgr, lifecycle, runtime


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    config.MAIN_BOT_USERNAME = (await bot.get_me()).username

    await bot_info.ensure_indexes()
    await ban_info.load()  # banned users are blocked from the first update
    lifecycle.bind(bot)    # lets the lifecycle talk to clone owners through the main bot

    dp = Dispatcher(disable_fsm=True)
    guard = ban.MainBanGuard()  # banned users never reach a handler
    dp.message.outer_middleware(guard)
    dp.callback_query.outer_middleware(guard)
    dp.include_router(clone.router)  # first: it owns the "?start=clone" deep link
    dp.include_router(clonemgr.router)
    dp.include_router(panal.build_router())
    dp.include_router(ban.build_router())
    dp.include_router(unban.build_router())
    dp.include_router(records.build_router())
    dp.include_router(start.router)

    await lifecycle.compensate_downtime()  # time the platform was offline does not count as "unused"
    await runtime.restore_all()  # clones come back after every restart
    background = lifecycle.start_background()  # idle pause + token watchdog
    try:
        await dp.start_polling(bot)
    finally:
        for task in background:
            task.cancel()
        await runtime.stop_all()


if __name__ == "__main__":
    asyncio.run(main())
