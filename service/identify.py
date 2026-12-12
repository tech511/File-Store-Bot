"""service/identify.py - what happens when someone opens a shortener link.

shareable link   t.me/<bot>?start=mon_<id>   (what the owner posts)
return link      t.me/<bot>?start=ok_<id>    (where the shortener website sends people after the ads)

owner / admin / premium  -> the files are delivered directly
normal user              -> image + caption + buttons: open link, tutorial, premium, use point
                            after the ads the user returns and the files are delivered
                            ("use point" is shown only when the owner set points)
"""
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import monetize_links, premium_user, setting_info
from service import delivery
from service.access import is_staff
from service.ui import btn, kb, quote, send_panel, tiny

log = logging.getLogger("identify")

ARROW = "&gt;&gt;"
MIN_SECONDS = 15       # a person cannot come back faster than this (the ads need time)
PENDING_TTL = 3600     # the task stays valid for one hour
MAX_PENDING = 5000     # keeps memory small
_PENDING: dict = {}    # (bot id, user id, link id) -> time the task panel was shown


def _mark(key: tuple):
    now = time.monotonic()
    started = _PENDING.get(key)
    if started is None or now - started > PENDING_TTL:  # a running task keeps its original time
        if len(_PENDING) >= MAX_PENDING:
            _PENDING.clear()
        _PENDING[key] = now


async def _record(bot: Bot, clone, chat_id: int, mon_id: str):
    """The saved shortener record, or None (the user is told why)."""
    if not clone.db.connected:
        await bot.send_message(chat_id, tiny("this bot is not ready yet. please try again later."))
        return None
    try:
        record = await monetize_links.get(clone, mon_id)
    except PyMongoError:
        await bot.send_message(chat_id, tiny("something went wrong. please try again later."))
        return None
    if record is None:
        await bot.send_message(chat_id, tiny("this link is invalid or expired."))
    return record


async def _free_pass(clone, user_id: int) -> bool:
    """Owner, admins and premium users skip the ads."""
    if is_staff(clone, user_id):
        return True
    try:
        return await premium_user.get(clone.db, user_id) is not None
    except PyMongoError:
        return False


async def show_panel(bot: Bot, clone, chat_id: int, user_id: int, record: dict, mon_id: str):
    settings = clone.settings
    _mark((bot.id, user_id, mon_id))
    caption = setting_info.get_text(settings, "shortener")
    tutorial = (settings.get("shortener") or {}).get("tutorial")
    buttons = [
        btn("open link", url=record["short_url"]),
        btn("tutorial", url=tutorial) if tutorial else btn("tutorial", "mon:tut"),
        btn("premium", "mon:premium"),
    ]
    daily = settings.get("points")  # "use point" only exists when the owner set points
    if daily:
        try:
            left = await clone.db.refresh_points(user_id, daily)
        except PyMongoError:
            left = 0
        buttons.append(btn(f"use point ({left})", f"mon:pt:{mon_id}"))
        caption += f"\n\n{ARROW} {tiny('points today')} : <b>{left}/{daily}</b>"
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    await send_panel(bot, chat_id, setting_info.get_image(settings, "shortener"), caption, kb(*rows))


async def _release(bot: Bot, clone, chat_id: int, user_id: int, record: dict, mon_id: str) -> bool:
    """The task is done: deliver the files. If delivery stops (for example the user still has to
    join a channel) the task stays valid, and the "try again" button comes back to the ok_ link."""
    key = (bot.id, user_id, mon_id)
    started = _PENDING.pop(key, None)  # one task = one delivery (also stops double taps)
    delivered = await delivery.deliver(bot, clone, chat_id, user_id, record["code"], retry=f"ok_{mon_id}")
    if not delivered and started is not None:
        _PENDING[key] = started
    return delivered


async def open_link(bot: Bot, clone, message: Message, mon_id: str):
    """Someone opened the shareable link."""
    chat_id, user_id = message.chat.id, message.from_user.id
    record = await _record(bot, clone, chat_id, mon_id)
    if record is None:
        return
    if await _free_pass(clone, user_id):
        await delivery.deliver(bot, clone, chat_id, user_id, record["code"], retry=f"mon_{mon_id}")
        return
    await show_panel(bot, clone, chat_id, user_id, record, mon_id)


async def verify_return(bot: Bot, clone, message: Message, mon_id: str):
    """Someone came back from the shortener website."""
    chat_id, user_id = message.chat.id, message.from_user.id
    record = await _record(bot, clone, chat_id, mon_id)
    if record is None:
        return
    if await _free_pass(clone, user_id):
        await delivery.deliver(bot, clone, chat_id, user_id, record["code"], retry=f"mon_{mon_id}")
        return

    started = _PENDING.get((bot.id, user_id, mon_id))
    if started is None or time.monotonic() - started > PENDING_TTL:
        return await show_panel(bot, clone, chat_id, user_id, record, mon_id)  # never opened the task: start it
    if time.monotonic() - started < MIN_SECONDS:
        await bot.send_message(chat_id, tiny("you came back too early. finish all the steps on the page first, then return."))
        return await show_panel(bot, clone, chat_id, user_id, record, mon_id)
    await _release(bot, clone, chat_id, user_id, record, mon_id)


async def on_use_point(cb: CallbackQuery, bot: Bot, clone):
    mon_id = cb.data.split(":")[2]
    daily = clone.settings.get("points")
    user_id, chat_id = cb.from_user.id, cb.message.chat.id
    if not daily:
        return await cb.answer(tiny("points are not available."), show_alert=True)
    try:
        record = await monetize_links.get(clone, mon_id)
        if record is None:
            return await cb.answer(tiny("this link is invalid or expired."), show_alert=True)
        if not await _free_pass(clone, user_id) and not await clone.db.spend_point(user_id, daily):
            return await cb.answer(tiny("no points left today. come back tomorrow or get premium."), show_alert=True)
    except PyMongoError:
        return await cb.answer(tiny("something went wrong. please try again."), show_alert=True)
    await cb.answer(tiny("1 point used"))
    try:
        await cb.message.delete()
    except TelegramAPIError:
        pass
    # the point counts as a finished task (so "try again" works if a channel still has to be joined)
    _PENDING[(bot.id, user_id, mon_id)] = time.monotonic() - MIN_SECONDS - 1
    await _release(bot, clone, chat_id, user_id, record, mon_id)


async def on_tutorial(cb: CallbackQuery):
    """Shown when the owner did not set a tutorial link."""
    await cb.answer(
        tiny("1. tap open link  2. finish the steps on the website  3. you return here and the files arrive."),
        show_alert=True,
    )


async def on_premium_info(cb: CallbackQuery, clone):
    text = "\n".join([
        f"{ARROW} <b>{tiny('premium')}</b>",
        "",
        quote(tiny("premium users open links directly. no ads, no waiting. contact the bot owner to get premium.")),
    ])
    markup = kb([btn("contact owner", url=f"tg://user?id={clone.owner_id}")], [btn("close", "close")])
    await cb.answer()
    await cb.message.answer(text, reply_markup=markup)
