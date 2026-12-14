"""handler/start.py - /start of the MAIN bot (+ help, about, close buttons)."""
import logging

from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message

import config
from database import user_info
from service.ui import btn, close_message, kb, send_log, send_panel, swap, tiny, user_log_text

log = logging.getLogger("start")

CB_CREATE = "create_clone"  # callback is connected in service/clone.py

router = Router()
router.message.filter(F.chat.type == "private")

PAGES = {
    "help": (config.HELP_IMAGE, config.HELP_CAPTION),
    "about": (config.ABOUT_IMAGE, config.ABOUT_CAPTION),
}


def start_markup():
    last = []
    if config.UPDATE_CHANNEL_URL:
        last.append(btn("update channel", url=config.UPDATE_CHANNEL_URL))
    last.append(btn("close", "close"))
    return kb(
        [btn("help", "nav:help"), btn("about", "nav:about")],
        [btn("create my own clone", CB_CREATE)],
        last,
    )


async def remember(bot: Bot, user):
    """Recognise new users (a database problem must never block the bot)."""
    try:
        doc = await user_info.register(bot, user)
        if doc:
            await send_log(bot, config.LOG_CHANNEL_ID, user_log_text(doc))
    except Exception:
        log.exception("could not save user %s", user.id)


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot):
    # 1) recognise new users
    await remember(bot, message.from_user)
    # 2) show the start panel
    await send_panel(bot, message.chat.id, config.START_IMAGE, tiny(config.START_CAPTION), start_markup())


@router.callback_query(F.data.in_({"nav:help", "nav:about"}))
async def on_page(cb: CallbackQuery):
    image, caption = PAGES[cb.data.split(":")[1]]
    await swap(cb, image, tiny(caption), kb([btn("back", "nav:home"), btn("close", "close")]))


@router.callback_query(F.data == "nav:home")
async def on_home(cb: CallbackQuery):
    await swap(cb, config.START_IMAGE, tiny(config.START_CAPTION), start_markup())


router.callback_query.register(close_message, F.data == "close")
