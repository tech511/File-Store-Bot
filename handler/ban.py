"""handler/ban.py - /ban <user id or @username> [reason] (main bot owner only) + the guard that blocks banned users.

Banning a person who created clones suspends ALL of his clones at once.
"""
import html
import logging

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import ban_info, user_info
from service import lifecycle
from service.mainaccess import MainOwnerOnly
from service.ui import mono, tiny

log = logging.getLogger("ban")

MAX_REASON = 200
USAGE = f"{tiny('usage:')} <code>/ban user_id reason</code>\n{tiny('you can also use @username. the reason is optional.')}"
DB_ERROR = "database error. please try again."


class MainBanGuard(BaseMiddleware):
    """Outer middleware of the main bot: banned users never reach a handler."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        reason = ban_info.BANNED.get(user.id) if user and user.id != config.OWNER_ID else None
        if reason is None:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(tiny("you are banned from using this bot."), show_alert=True)
        elif event.chat.type == "private":
            await event.answer(f"🚫 {tiny('you are banned from using this bot.')}\n{tiny('reason')} : {html.escape(reason)}")


async def resolve_target(bot: Bot, arg: str):
    """'123456' or '@name' -> (user id, name, username, error). @username must be a known user."""
    if arg.isascii() and arg.isdigit():
        user_id = int(arg)
        name, username = "", None
        doc = await user_info.get(user_id) or await ban_info.get(user_id)
        if doc is None:  # never started the bot: ask Telegram if it can tell us the name
            try:
                chat = await bot.get_chat(user_id)
                name, username = chat.full_name or "", chat.username
            except TelegramAPIError:
                pass
        return user_id, name, username, None
    if arg.startswith("@") and len(arg) > 1:
        doc = await user_info.find_username(arg[1:]) or await ban_info.find_username(arg[1:])
        if doc is None:
            return None, "", None, "i do not know this username. use the user id instead."
        return doc["_id"], doc.get("name", ""), doc.get("username"), None
    return None, "", None, None


async def cmd_ban(message: Message, bot: Bot, command: CommandObject):
    parts = (command.args or "").split(None, 1)
    if not parts:
        return await message.answer(USAGE)
    try:
        user_id, name, username, error = await resolve_target(bot, parts[0])
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if error:
        return await message.answer(tiny(error))
    if user_id is None:
        return await message.answer(USAGE)
    if user_id == config.OWNER_ID:
        return await message.answer(tiny("you cannot ban yourself."))
    reason = parts[1].strip()[:MAX_REASON] if len(parts) > 1 else config.DEFAULT_BAN_REASON

    try:
        result = await ban_info.ban(user_id, reason, message.from_user.id, name, username)
        if result == "already":
            return await message.answer(tiny("this user is already banned."))
        stopped = await lifecycle.suspend_owner(user_id)  # all his clones stop now
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await lifecycle.dm(user_id, f"🚫 {tiny('you are banned from using this bot.')}\n{tiny('reason')} : {html.escape(reason)}")
    lines = [f"🚫 <b>{tiny('user banned')}</b>", "", f"{tiny('id')} : {mono(str(user_id))}", f"{tiny('reason')} : {html.escape(reason)}"]
    if stopped:
        lines.append(f"{tiny('clones suspended')} : " + " ".join(f"@{n}" for n in stopped))
    await message.answer("\n".join(lines))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.middleware(MainOwnerOnly())
    router.message.register(cmd_ban, Command("ban"))
    return router
