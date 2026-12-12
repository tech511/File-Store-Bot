"""plugin/start.py - /start of every CLONE bot (fixed buttons, custom image/caption)."""
import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

import config
from database import setting_info
from service import delivery, identify
from service import session as sess
from service.ui import btn, close_message, kb, send_log, send_panel, swap, user_log_text

log = logging.getLogger("clone.start")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{6,64}")


def start_markup():
    """Same keyboard for every clone - owners cannot change it."""
    create = []
    if config.MAIN_BOT_USERNAME:
        url = f"https://t.me/{config.MAIN_BOT_USERNAME}?start={config.CLONE_PAYLOAD}"
        create = [btn("create my own clone", url=url)]
    return kb(
        [btn("help", "nav:help"), btn("about", "nav:about")],
        create,
        [btn("setting", "st:home"), btn("close", "close")],
    )


async def cmd_start(message: Message, bot: Bot, clone, command: CommandObject):
    user = message.from_user
    await sess.end(bot, user.id)
    # remember the user in the clone owner's database (only when connected)
    if clone.db.connected:
        try:
            doc = await clone.db.register(bot, user)
            if doc:
                log_channel = clone.settings.get("log_channel") or {}
                await send_log(bot, log_channel.get("id"), user_log_text(doc))
        except Exception:
            log.exception("clone %s: could not save user", clone.bot_id)
    # /start <something> = someone opened a shared link
    arg = command.args or ""
    if arg.startswith("mon_") and CODE_RE.fullmatch(arg):    # shortener link
        return await identify.open_link(bot, clone, message, arg[4:])
    if arg.startswith("ok_") and CODE_RE.fullmatch(arg):     # back from the shortener website
        return await identify.verify_return(bot, clone, message, arg[3:])
    if CODE_RE.fullmatch(arg):                               # normal link
        return await delivery.deliver(bot, clone, message.chat.id, user.id, arg)
    await send_panel(
        bot,
        message.chat.id,
        setting_info.get_image(clone.settings, "start"),
        setting_info.get_text(clone.settings, "start"),
        start_markup(),
    )


async def on_page(cb: CallbackQuery, clone):
    key = cb.data.split(":")[1]  # help / about
    await swap(
        cb,
        setting_info.get_image(clone.settings, key),
        setting_info.get_text(clone.settings, key),
        kb([btn("back", "nav:home"), btn("close", "close")]),
    )


async def on_home(cb: CallbackQuery, clone):
    await swap(
        cb,
        setting_info.get_image(clone.settings, "start"),
        setting_info.get_text(clone.settings, "start"),
        start_markup(),
    )


def build_router() -> Router:
    """A new router per clone (aiogram routers can only have one parent)."""
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.register(cmd_start, CommandStart())
    router.callback_query.register(on_page, F.data.in_({"nav:help", "nav:about"}))
    router.callback_query.register(on_home, F.data == "nav:home")
    router.callback_query.register(identify.on_tutorial, F.data == "mon:tut")
    router.callback_query.register(identify.on_premium_info, F.data == "mon:premium")
    router.callback_query.register(identify.on_use_point, F.data.startswith("mon:pt:"))
    router.callback_query.register(close_message, F.data == "close")
    return router
