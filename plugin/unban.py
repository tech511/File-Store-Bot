"""plugin/unban.py - /unban [user id] (owner only)."""
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from pymongo.errors import PyMongoError

from database import clone_ban_user
from plugin.setting import DB_ERROR, NEED_DB, OwnerOnly
from service import session as sess
from service.ui import mono, tiny

USAGE = f"{tiny('usage:')} <code>/unban user_id</code>"


async def cmd_unban(message: Message, bot: Bot, clone, command: CommandObject):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    arg = (command.args or "").strip()
    if not arg.isdigit():
        return await message.answer(USAGE)
    user_id = int(arg)
    try:
        done = await clone_ban_user.unban(clone.db, user_id)  # ban list -> normal users
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if not done:
        return await message.answer(tiny("this user is not in your ban list."))
    clone.banned.pop(user_id, None)  # can use the bot again instantly
    await message.answer(f"✅ {tiny('user unbanned')}\n\n{tiny('id')} : {mono(str(user_id))}")


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.middleware(OwnerOnly())
    router.message.register(cmd_unban, Command("unban"))
    return router
