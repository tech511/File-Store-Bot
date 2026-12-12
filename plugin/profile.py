"""plugin/profile.py - /profile: deep information about one user (owner + admins)."""
import html

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import clone_ban_user, premium_user
from plugin.setting import DB_ERROR, NEED_DB, header
from service import session as sess
from service.access import StaffOnly, is_admin, is_owner
from service.session import has_session
from service.ui import btn, kb, quote, send_panel, tiny

RULE = "─────────────────────"


async def _live_chat(bot: Bot, user_id: int):
    """Fresh data from Telegram (works for users who talked to the bot). Never raises."""
    try:
        return await bot.get_chat(user_id)
    except TelegramAPIError:
        return None


async def _photo(bot: Bot, user_id: int):
    try:
        photos = await bot.get_user_profile_photos(user_id, limit=1)
        return photos.photos[0][-1].file_id if photos.total_count else None
    except (TelegramAPIError, IndexError):
        return None


def _stamp(value) -> str:
    return f"{value:%Y.%m.%d %H:%M:%S} UTC" if value else "unknown"


def build_text(clone, doc: dict, live, ban, plan=None) -> str:
    user_id = doc["_id"]
    full = doc.get("name") or ""
    first = (live.first_name if live else None) or doc.get("first_name") or full.split(" ", 1)[0]
    last = (live.last_name if live else None) or doc.get("last_name") or (full.split(" ", 1)[1] if " " in full else "")
    username = (live.username if live else None) or doc.get("username")
    bio = ((live.bio if live else None) or doc.get("bio") or "")[:300]
    premium = doc.get("is_premium")
    role = "owner" if is_owner(clone, user_id) else "admin" if is_admin(clone, user_id) else "user"

    main = [
        f"{tiny('first name')} : {html.escape(first) or '-'}",
        f"{tiny('last name')} : {html.escape(last) or '-'}",
        f"{tiny('user id')} : <code>{user_id}</code>",
        f"{tiny('username')} : {'@' + username if username else '-'}",
        f"{tiny('user link')} : <a href=\"tg://user?id={user_id}\">{tiny('click here')}</a>",
        f"{tiny('last seen')} : <code>{_stamp(doc.get('last_seen'))}</code>",
        f"{tiny('premium')} : {tiny('unknown' if premium is None else 'yes' if premium else 'no')}",
        f"{tiny('role')} : {tiny(role)}",
    ]
    if plan:  # premium plan of this bot (not the Telegram Premium line above)
        left = premium_user.days_left(plan)
        main.append(f"{tiny('premium plan')} : {tiny('lifetime' if left is None else f'{left} days left')}")
    if ban:
        main.append(f"{tiny('banned')} : {tiny('yes')} - {html.escape(ban.get('reason', ''))}")
    lines = [quote("\n".join(main)), RULE, quote(f"{tiny('bio')} : {html.escape(bio) if bio else '-'}")]
    lines.append(f"{tiny('joined this chat on')} : <code>{_stamp(doc.get('joined'))}</code>")
    return "\n".join(lines)


async def cmd_profile(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    session = sess.start(bot.id, message.from_user.id, "profile")
    text = "\n".join([
        header("👤", "user profile"), "",
        tiny("send the user id, or forward a message from the user."),
    ])
    prompt = await message.answer(text, reply_markup=kb([btn("cancel", "pf:cancel")]))
    sess.set_prompt(session, prompt)


async def on_user(message: Message, bot: Bot, clone, session):
    origin = message.forward_origin
    if origin is not None:
        if origin.type != "user":
            return await message.answer(tiny("that forward hides the sender. send the user id instead."))
        user_id = origin.sender_user.id
    elif message.text and message.text.strip().isdigit():
        user_id = int(message.text.strip())
    else:
        return await message.answer(tiny("send the user id (numbers only)."))

    try:
        doc = await clone.db.db[config.CLONE_USERS_COLLECTION].find_one({"_id": user_id})
        plan = None
        if doc is None:  # premium users live in their own page
            plan = await premium_user.get(clone.db, user_id)
            doc = plan
        ban = await clone_ban_user.get(clone.db, user_id)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    doc = doc or ban  # a banned user lives in the ban list
    if doc is None:
        return await message.answer(tiny("this user is not in your database."))

    live = await _live_chat(bot, user_id)
    photo = await _photo(bot, user_id)
    await sess.end(bot, message.from_user.id)
    await send_panel(bot, message.chat.id, photo, build_text(clone, doc, live, ban, plan), kb([btn("close", "close")]))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_profile, Command("profile"))
    router.message.register(on_user, has_session("profile"))
    router.callback_query.register(on_cancel, F.data == "pf:cancel")
    return router
