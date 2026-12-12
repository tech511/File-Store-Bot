"""plugin/del_premium.py - /del_premium [user id] (OWNER ONLY). Same style as /unban."""
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from pymongo.errors import PyMongoError

from database import premium_user
from plugin.setting import DB_ERROR, NEED_DB, OwnerOnly
from service import session as sess
from service.ui import mono, tiny

ARROW = "&gt;&gt;"
USAGE = f"{tiny('usage:')} <code>/del_premium user_id</code>"


async def cmd_del_premium(message: Message, bot: Bot, clone, command: CommandObject):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    arg = (command.args or "").strip()
    if not arg.isdigit():
        return await message.answer(USAGE)
    user_id = int(arg)
    try:
        done = await premium_user.remove(clone.db, user_id)  # premium list -> normal users
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if not done:
        return await message.answer(tiny("this user is not in your premium list."))
    await message.answer(f"{ARROW} {tiny('premium removed')}\n\n{tiny('id')} : {mono(str(user_id))}")
    try:
        await bot.send_message(user_id, f"{ARROW} {tiny('your premium ended.')}")
    except TelegramAPIError:
        pass


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.middleware(OwnerOnly())
    router.message.register(cmd_del_premium, Command("del_premium"))
    return router
