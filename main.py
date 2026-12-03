"""main.py - starts the main bot and restores all saved clones."""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import config
from database import bot_info
from handler import start
from service import clone, runtime


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    config.MAIN_BOT_USERNAME = (await bot.get_me()).username

    await bot_info.ensure_indexes()

    dp = Dispatcher(disable_fsm=True)
    dp.include_router(clone.router)  # first: it owns the "?start=clone" deep link
    dp.include_router(start.router)

    await runtime.restore_all()  # clones come back after every restart
    try:
        await dp.start_polling(bot)
    finally:
        await runtime.stop_all()


if __name__ == "__main__":
    asyncio.run(main())
