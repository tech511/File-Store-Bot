"""plugin/shorter.py - /shortener: turn one of THIS bot's links into a monetized link (owner + admins).

The owner must have set a shortener in /setting first. The link you send must
have been created by this same bot (/genlink, /batch or /tlink).
"""
import html
import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import monetize_links, special_links
from plugin.genlink import link_text
from plugin.setting import DB_ERROR, NEED_DB, head
from service import session as sess
from service import shortener
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, kb, tiny

log = logging.getLogger("shorter")
LINK_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_-]+)", re.I)


def share_url(clone, mon_id: str) -> str:
    return f"https://t.me/{clone.username}?start=mon_{mon_id}"


def result_markup(url: str):
    return kb([btn("copy link", copy=url)], [btn("close", "close")])


async def cmd_shortener(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    setup = clone.settings.get("shortener") or {}
    if not (setup.get("domain") and setup.get("api")):
        return await message.answer(tiny("no shortener is set. the bot owner must set one in /setting first."))
    session = sess.start(bot.id, message.from_user.id, "mon:link")
    text = "\n".join([
        head("shortener"), "",
        tiny("send the link you want to monetize."),
        tiny("it must be a link created by this bot."),
    ])
    prompt = await message.answer(text, reply_markup=kb([btn("cancel", "mon:cancel")]))
    sess.set_prompt(session, prompt)


async def on_link(message: Message, bot: Bot, clone, session):
    match = LINK_RE.fullmatch((message.text or "").strip())
    if not match:
        return await message.answer(tiny("send a link like") + f" <code>https://t.me/{clone.username}?start=...</code>")
    username, code = match.groups()
    if username.lower() != clone.username.lower():
        return await message.answer(tiny("this link was not created by this bot. links from other bots do not work."))
    if code.startswith(("mon_", "ok_")):
        return await message.answer(tiny("this is already a shortener link."))

    try:
        if (await special_links.resolve(clone, code))[0] is None:
            return await message.answer(tiny("this link does not exist anymore. create it again with /genlink, /batch or /tlink."))
        existing = await monetize_links.find_by_code(clone, code)  # same link twice: reuse, no new api call
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if existing:
        await sess.end(bot, message.from_user.id)
        url = share_url(clone, existing["_id"])
        return await message.answer(link_text("shortener link", url, "this link already had a shortener link."), reply_markup=result_markup(url))

    setup = clone.settings["shortener"]
    mon_id = monetize_links.new_id()
    wait = await message.answer(tiny("generating the shortener link..."))
    try:  # the website sends people back to ok_<id> after the ads
        short = await shortener.shorten(setup["domain"], setup["api"], f"https://t.me/{clone.username}?start=ok_{mon_id}")
    except shortener.ShortenerError as error:
        await wait.delete()
        return await message.answer(tiny(f"the shortener failed: {html.escape(str(error))}. check your shortener in /setting."))
    await wait.delete()

    try:
        await monetize_links.create(clone, mon_id, code, f"https://t.me/{clone.username}?start={code}", short, message.from_user.id)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await sess.end(bot, message.from_user.id)
    url = share_url(clone, mon_id)
    await message.answer(link_text("your shortener link is ready", url, "normal users finish the ads first. premium users open it directly."), reply_markup=result_markup(url))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_shortener, Command("shortener"))
    router.message.register(on_link, has_session("mon:"))
    router.callback_query.register(on_cancel, F.data == "mon:cancel")
    return router
