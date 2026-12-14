"""handler/unban.py - /unban <user id or @username> (main bot owner only).

The user can use the main bot again and his suspended clones start again.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from pymongo.errors import PyMongoError

from database import ban_info
from handler.ban import DB_ERROR, resolve_target
from service import lifecycle
from service.mainaccess import MainOwnerOnly
from service.ui import mono, tiny

log = logging.getLogger("unban")

USAGE = f"{tiny('usage:')} <code>/unban user_id</code>\n{tiny('you can also use @username.')}"


async def cmd_unban(message: Message, bot: Bot, command: CommandObject):
    arg = (command.args or "").strip()
    if not arg:
        return await message.answer(USAGE)
    try:
        user_id, _name, _username, error = await resolve_target(bot, arg)
        if error:
            return await message.answer(tiny(error))
        if user_id is None:
            return await message.answer(USAGE)
        if not await ban_info.unban(user_id):  # ban list -> normal users
            return await message.answer(tiny("this user is not in the ban list."))
        started = await lifecycle.unsuspend_owner(user_id)  # his clones run again
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    note = tiny("you can use this bot again.")
    if started:
        note += "\n" + tiny("your bots are running again:") + " " + " ".join(f"@{n}" for n in started)
    await lifecycle.dm(user_id, f"✅ <b>{tiny('you are unbanned')}</b>\n\n{note}")
    lines = [f"✅ <b>{tiny('user unbanned')}</b>", "", f"{tiny('id')} : {mono(str(user_id))}"]
    if started:
        lines.append(f"{tiny('clones started')} : " + " ".join(f"@{n}" for n in started))
    await message.answer("\n".join(lines))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.middleware(MainOwnerOnly())
    router.message.register(cmd_unban, Command("unban"))
    return router
