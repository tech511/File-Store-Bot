"""plugin/ban.py - /ban [user id] {reason} (owner only) + the guard that blocks banned users."""
import html

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import clone_ban_user, setting_info
from plugin.setting import DB_ERROR, NEED_DB, OwnerOnly
from service import session as sess
from service.ui import mono, tiny

MAX_REASON = 200
USAGE = f"{tiny('usage:')} <code>/ban user_id reason</code>\n{tiny('the reason is optional.')}"


class BanGuard(BaseMiddleware):
    """Outer middleware of every clone: banned users never reach a handler."""

    async def __call__(self, handler, event, data):
        clone, user = data["clone"], data.get("event_from_user")
        reason = clone.banned.get(user.id) if user and user.id != clone.owner_id else None
        if reason is None:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(tiny("you are banned from using this bot."), show_alert=True)
        elif event.chat.type == "private":
            await event.answer(f"🚫 {tiny('you are banned from using this bot.')}\n{tiny('reason')} : {html.escape(reason)}")


async def cmd_ban(message: Message, bot: Bot, clone, command: CommandObject):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    parts = (command.args or "").split(None, 1)
    if not parts or not parts[0].isdigit():
        return await message.answer(USAGE)
    user_id = int(parts[0])
    reason = parts[1].strip()[:MAX_REASON] if len(parts) > 1 else config.DEFAULT_BAN_REASON
    if user_id == clone.owner_id:
        return await message.answer(tiny("you cannot ban yourself."))

    try:
        result = await clone_ban_user.ban(clone.db, user_id, reason, message.from_user.id)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if result == "missing":
        return await message.answer(tiny("this user is not in your database. they must start your bot first."))
    if result == "already":
        return await message.answer(tiny("this user is already banned."))
    clone.banned[user_id] = reason  # blocked instantly
    admins = clone.settings.get("admins", [])
    if any(a["id"] == user_id for a in admins):  # a banned admin loses admin rights
        await setting_info.save(clone, "admins", [a for a in admins if a["id"] != user_id])
    await message.answer(
        f"🚫 {tiny('user banned')}\n\n{tiny('id')} : {mono(str(user_id))}\n{tiny('reason')} : {html.escape(reason)}"
    )


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.middleware(OwnerOnly())
    router.message.register(cmd_ban, Command("ban"))
    return router
