"""plugin/add_premium.py - /add_premium: promote a normal user to premium (OWNER ONLY).

Flow: /add_premium -> send @username, user id or a forwarded message -> choose the duration with buttons.
The user moves from the users page to the premium_user page (database/premium_user.py).
"""
import html

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import premium_user
from plugin.setting import DB_ERROR, NEED_DB, OwnerOnly, head, next_step, row
from service import session as sess
from service import userref
from service.session import has_session
from service.ui import btn, kb, quote, tiny

ARROW = "&gt;&gt;"
DURATIONS = [(7, "7 days"), (14, "14 days"), (21, "21 days"), (30, "1 month"), (90, "3 months"), (180, "6 months"), (0, "lifetime")]


def time_markup():
    buttons = [btn(label, f"pm:d:{days}") for days, label in DURATIONS]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([btn("cancel", "pm:cancel")])
    return kb(*rows)


def expiry_text(expires) -> str:
    return "lifetime" if expires is None else f"until {expires:%Y-%m-%d %H:%M} UTC"


async def cmd_add_premium(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    session = sess.start(bot.id, message.from_user.id, "prem:user")
    text = "\n".join([
        head("add premium"), "",
        tiny("send the @username or the user id, or forward a message from the user."),
        tiny("the user must have started your bot."),
    ])
    prompt = await message.answer(text, reply_markup=kb([btn("cancel", "pm:cancel")]))
    sess.set_prompt(session, prompt)


async def on_user(message: Message, bot: Bot, clone, session):
    if session.kind != "prem:user":
        return await message.answer(tiny("please choose the duration with the buttons."))
    try:
        doc, status, error = await userref.lookup(clone, message)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if error:
        return await message.answer(tiny(error))
    if status == "banned":
        return await message.answer(tiny("this user is banned. unban them first."))
    if doc["_id"] == clone.owner_id:
        return await message.answer(tiny("the owner does not need premium."))

    name = html.escape(doc.get("name") or str(doc["_id"]))
    info = [row("user", name), row("id", f"<code>{doc['_id']}</code>")]
    if status == "premium":
        left = premium_user.days_left(doc)
        info.append(row("current", tiny("lifetime" if left is None else f"{left} days left")))
    caption = "\n".join([head("add premium"), "", quote("\n".join(info)), "", tiny("choose how long this user has premium."
                         + (" the time is added to the current premium." if status == "premium" else ""))])
    await next_step(message, bot, session, "prem:time", caption, time_markup(), uid=doc["_id"], name=doc.get("name") or "")


async def on_time(cb: CallbackQuery, bot: Bot, clone):
    session = sess.get(bot.id, cb.from_user.id)
    if session is None or session.kind != "prem:time":
        return await cb.answer(tiny("this session expired. send /add_premium again."), show_alert=True)
    days = int(cb.data.split(":")[2]) or None  # 0 = lifetime
    user_id = session.data["uid"]
    try:
        result, expires = await premium_user.add(clone.db, user_id, days, cb.from_user.id)
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    await cb.answer()
    await sess.end(bot, cb.from_user.id)

    name = html.escape(session.data.get("name") or str(user_id))
    if result == "missing":
        text = tiny("this user is not a normal user anymore.")
    elif result == "lifetime_kept":
        text = f"{ARROW} {name} " + tiny("already has lifetime premium.")
    else:
        verb = "is now premium" if result == "added" else "premium extended"
        text = f"{ARROW} {name} " + tiny(f"{verb} - {expiry_text(expires)}")
        try:  # tell the user (ignored when they blocked the bot)
            await bot.send_message(user_id, f"{ARROW} <b>{tiny('premium')}</b>\n\n" + quote(tiny(f"you have premium {expiry_text(expires)}. enjoy direct access without ads.")))
        except TelegramAPIError:
            pass
    await bot.send_message(cb.message.chat.id, text, reply_markup=kb([btn("close", "close")]))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = OwnerOnly()
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_add_premium, Command("add_premium"))
    router.message.register(on_user, has_session("prem:"))
    router.callback_query.register(on_time, F.data.startswith("pm:d:"))
    router.callback_query.register(on_cancel, F.data == "pm:cancel")
    return router
