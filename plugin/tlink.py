"""plugin/tlink.py - /tlink: links that stop working after a time (owner + admins).

Flow: /tlink -> single file | multiple file -> forward from a db channel
(same checks as /genlink and /batch) -> choose how long the link works.
The duration is saved in link_info; the link is removed when it ends.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import link_info
from plugin.genlink import link_markup, link_text, link_url, ready_error, verify_source
from plugin.setting import DB_ERROR, header, next_step, row
from service import session as sess
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, format_duration, kb, parse_duration, quote, swap, tiny

PRESETS = [[300, 900, 1800], [3600, 10800, 21600], [43200]]  # 5m 15m 30m / 1h 3h 6h / 12h


def cancel_markup():
    return kb([btn("cancel", "tl:cancel")])


def menu_text(active: int) -> str:
    modes = quote("\n".join([
        f"📄 <b>{tiny('single file')}</b> - {tiny('one file')}",
        f"🗂 <b>{tiny('multiple file')}</b> - {tiny('a range of files, like')} <code>/batch</code>",
    ]))
    info = quote("\n".join([
        row("active time links", f"<code>{active}/{config.MAX_TLINKS}</code>"),
        row("longest duration", f"<code>{format_duration(config.TLINK_MAX)}</code>"),
    ]))
    return "\n".join([header("⏱", "time link"), "", modes, "", info])


def time_markup():
    rows = [[btn(format_duration(s), f"tl:t:{s}") for s in line] for line in PRESETS]
    rows.append([btn("custom time", "tl:t:custom")])
    rows.append([btn("cancel", "tl:cancel")])
    return kb(*rows)


def time_text() -> str:
    return "\n".join([
        header("⏱", "link duration"), "",
        tiny("choose how long this link works. after that it is deleted."),
        "",
        quote(row("allowed", f"<code>{format_duration(config.TLINK_MIN)}</code> - <code>{format_duration(config.TLINK_MAX)}</code>")),
    ])


async def _check_ready(clone):
    """Returns an error text or None. Also enforces the active-link limit."""
    error = ready_error(clone)
    if error:
        return error
    try:
        active = await link_info.count_tlinks(clone)
    except PyMongoError:
        return DB_ERROR
    if active >= config.MAX_TLINKS:
        return f"{active} time links are already active (maximum {config.MAX_TLINKS}). wait for one to expire or delete it with /del_link."
    return None


async def cmd_tlink(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    error = await _check_ready(clone)
    if error:
        return await message.answer(tiny(error))
    active = await link_info.count_tlinks(clone)
    markup = kb([btn("single file", "tl:single"), btn("multiple file", "tl:multi")], [btn("close", "close")])
    await message.answer(menu_text(active), reply_markup=markup)


async def on_mode(cb: CallbackQuery, bot: Bot, clone):
    mode = cb.data.split(":")[1]  # single / multi
    error = await _check_ready(clone)
    if error:
        return await cb.answer(tiny(error), show_alert=True)
    if mode == "single":
        session = sess.start(bot.id, cb.from_user.id, "tl:file", mode=mode)
        text = tiny("forward the file from your db channel now.")
    else:
        session = sess.start(bot.id, cb.from_user.id, "tl:first", mode=mode)
        text = tiny("forward the FIRST message of the range from your db channel.")
    sess.set_prompt(session, await swap(cb, None, text, cancel_markup()))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


async def to_time(message: Message, bot: Bot, session, channel_id: int, first: int, last: int):
    await next_step(message, bot, session, "tl:time", time_text(), time_markup(), channel=channel_id, first=first, last=last)


async def on_message(message: Message, bot: Bot, clone, session):
    kind = session.kind
    if kind == "tl:time":
        return await message.answer(tiny("please choose the time with the buttons."))
    if kind == "tl:custom":
        seconds = parse_duration(message.text or "")
        if seconds is None:
            return await message.answer(tiny("wrong format. use something like") + " <code>1h32m30s</code> " + tiny("(no spaces)."))
        if not config.TLINK_MIN <= seconds <= config.TLINK_MAX:
            return await message.answer(tiny(f"time must be between {format_duration(config.TLINK_MIN)} and {format_duration(config.TLINK_MAX)}."))
        return await finalize(bot, clone, message.chat.id, message.from_user.id, session, seconds)

    if kind == "tl:file" and message.text:
        return await message.answer(tiny("please forward a file, not a text message."))
    channel_id, message_id, error = await verify_source(bot, clone, message)  # same checks as /genlink and /batch
    if error:
        return await message.answer(tiny(error))

    if kind == "tl:file":
        return await to_time(message, bot, session, channel_id, message_id, message_id)
    if kind == "tl:first":
        caption = tiny("first message saved ✅") + "\n" + tiny("now forward the LAST message of the range.")
        return await next_step(message, bot, session, "tl:last", caption, cancel_markup(), first=message_id, channel=channel_id)

    # tl:last
    if channel_id != session.data["channel"]:
        return await message.answer(tiny("both messages must come from the same channel. forward the last message again."))
    first = session.data["first"]
    if message_id < first:
        return await message.answer(tiny("the last message must be newer than the first one. forward it again."))
    total = message_id - first + 1
    if total > config.MAX_BATCH:
        return await message.answer(tiny(f"too many messages: {total}. the maximum is {config.MAX_BATCH}. forward an earlier last message."))
    await to_time(message, bot, session, channel_id, first, message_id)


async def on_time(cb: CallbackQuery, bot: Bot, clone):
    session = sess.get(bot.id, cb.from_user.id)
    if session is None or session.kind != "tl:time":
        return await cb.answer(tiny("this session expired. send /tlink again."), show_alert=True)
    value = cb.data.split(":")[2]
    if value == "custom":
        caption = "\n".join([
            header("⏱", "custom time"), "",
            tiny("send the time in this format, no spaces:"),
            "<code>1h32m30s</code>",
            tiny(f"minimum {format_duration(config.TLINK_MIN)}, maximum {format_duration(config.TLINK_MAX)}."),
        ])
        session.kind = "tl:custom"
        sess.set_prompt(session, await swap(cb, None, caption, cancel_markup()))
        return
    seconds = int(value)
    if not config.TLINK_MIN <= seconds <= config.TLINK_MAX:
        return await cb.answer(tiny("invalid time."), show_alert=True)
    await cb.answer()
    await finalize(bot, clone, cb.message.chat.id, cb.from_user.id, session, seconds)


def _spawn_expiry(clone, code: str, seconds: int):
    """Delete the link exactly when it ends (at most 5 of these exist, so it is cheap).
    If the bot restarts first, the database's own TTL index removes it."""

    async def _expire():
        await asyncio.sleep(seconds)
        if clone.db.connected:
            try:
                await link_info.delete(clone, code)
            except PyMongoError:
                pass

    task = asyncio.create_task(_expire())
    clone.bg_tasks.add(task)
    task.add_done_callback(clone.bg_tasks.discard)


async def finalize(bot: Bot, clone, chat_id: int, user_id: int, session, seconds: int):
    data = session.data
    try:
        if await link_info.count_tlinks(clone) >= config.MAX_TLINKS:  # re-check: someone may have been faster
            await sess.end(bot, user_id)
            return await bot.send_message(chat_id, tiny(f"the limit of {config.MAX_TLINKS} active time links was reached."))
        code = await link_info.create_tlink(clone, data["mode"], data["channel"], data["first"], data["last"], seconds)
    except PyMongoError:
        return await bot.send_message(chat_id, tiny(DB_ERROR))
    await sess.end(bot, user_id)
    _spawn_expiry(clone, code, seconds)

    url = link_url(clone, code)
    ends = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    count = data["last"] - data["first"] + 1
    kind = "single file" if data["mode"] == "single" else f"multiple files (up to {count} messages)"
    extra = f"{kind} - works for {format_duration(seconds)} - ends at {ends:%H:%M:%S} UTC"
    await bot.send_message(chat_id, link_text("your time link is ready", url, extra), reply_markup=link_markup(url))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_tlink, Command("tlink"))
    router.message.register(on_message, has_session("tl:"))
    router.callback_query.register(on_mode, F.data.in_({"tl:single", "tl:multi"}))
    router.callback_query.register(on_time, F.data.startswith("tl:t:"))
    router.callback_query.register(on_cancel, F.data == "tl:cancel")
    return router
