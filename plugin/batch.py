"""plugin/batch.py - /batch: one link for many files (owner + admins).

Same checks as /genlink, but the FIRST and then the LAST message of a range
are forwarded from the SAME db channel. Everything in between is included.
"""
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import link_info
from plugin.genlink import link_markup, link_text, link_url, ready_error, verify_source
from service import session as sess
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, kb, tiny


def cancel_markup():
    return kb([btn("cancel", "bt:cancel")])


async def cmd_batch(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    error = ready_error(clone)
    if error:
        return await message.answer(tiny(error))
    session = sess.start(bot.id, message.from_user.id, "batch:first")
    prompt = await message.answer(
        tiny("forward the FIRST message of the range from your db channel."),
        reply_markup=cancel_markup(),
    )
    sess.set_prompt(session, prompt)


async def on_message(message: Message, bot: Bot, clone, session):
    channel_id, message_id, error = await verify_source(bot, clone, message)
    if error:
        return await message.answer(tiny(error))

    # step 1: first message saved, ask for the last one
    if session.kind == "batch:first":
        session.kind = "batch:last"
        session.data.update(first=message_id, channel=channel_id)
        session.expires = time.time() + config.SESSION_TTL
        try:
            await bot.delete_message(*session.prompt)
        except TelegramAPIError:
            pass
        prompt = await message.answer(
            tiny("first message saved ✅") + "\n" + tiny("now forward the LAST message of the range."),
            reply_markup=cancel_markup(),
        )
        sess.set_prompt(session, prompt)
        return

    # step 2: last message -> check the range and create the link
    if channel_id != session.data["channel"]:
        return await message.answer(tiny("both messages must come from the same channel. forward the last message again."))
    first = session.data["first"]
    if message_id < first:
        return await message.answer(tiny("the last message must be newer than the first one. forward it again."))
    total = message_id - first + 1
    if total > config.MAX_BATCH:
        return await message.answer(tiny(f"too many messages: {total}. the maximum is {config.MAX_BATCH}. forward an earlier last message."))
    try:
        code = await link_info.create(clone, "batch", channel_id, first, message_id)
    except PyMongoError:
        return await message.answer(tiny("database error - check your database and try again."))
    await sess.end(bot, message.from_user.id)
    url = link_url(clone, code)
    extra = f"covers up to {total} messages (first and last included). deleted messages are skipped."
    await message.answer(link_text("your batch link is ready", url, extra), reply_markup=link_markup(url, code))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_batch, Command("batch"))
    router.message.register(on_message, has_session("batch"))
    router.callback_query.register(on_cancel, F.data == "bt:cancel")
    return router
